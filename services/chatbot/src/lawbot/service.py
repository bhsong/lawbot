"""Question answering flow, independent of the UI (used by the web app's web.py and by evaluation).

Embedding and reranking use the model server; chat uses a dedicated generation API. The article index,
retrieval, decree filter and prompt assembly happen here in the web app. This module does not import the web
server (fastapi); tests/test_pipeline.py checks this.
"""

import asyncio
import json
import os
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from functools import cached_property, partial
from pathlib import Path
from time import monotonic
from typing import Any, cast

import httpx
from openai import OpenAI

from lawbot import consult_trace, corpus_store, deploy, manifest
from lawbot import decree as decree_filter
from lawbot.answer_format import calculator_evidence, mark_unverified, review_answer
from lawbot.api_client import (
    REQUEST_ID,
    Embedder,
    ModelLoadError,
    ModelServerClient,
    ModelServerError,
    ModelServerTimeout,
    embedding_revision,
    request_timeout,
)
from lawbot.calc_corpus import calculator_compatibility, database_calculator_compatibility
from lawbot.calc_router import check_conclusion, prompt_suffix, route_calculation
from lawbot.citation import check_spans
from lawbot.embed_cache import EmbedCache, EmbeddingCacheUnavailable, cache_key, embedding_metadata
from lawbot.hits import Hit, Timing
from lawbot.inference import InferenceControlError, failure_fields
from lawbot.llm import LLM, convert_error
from lawbot.paths import ROOT
from lawbot.reranker import Reranker
from lawbot.retriever import Retriever
from lawbot_common import api
from lawbot_common.logs import logger
from lawbot_common.model_use import mark_use
from lawbot_common.readiness import Readiness, ReadinessError
from lawbot_common.readiness import server_wait as server_wait

log = logger('lawbot', 'lawbot')

TOP_K = 3  # Number of statutory articles passed to the answer model, excluding decree attachments.
REVISION_CHECK_INTERVAL = 60.0
# tests swap Retriever, Reranker, LLM, ModelServerClient and OpenAI as attributes of this module (load_app reads them at call time)


class AskError(Exception):
    """Error during ask: ``kind`` (request-log error_type and user message), ``stage`` (the failing stage). The original exception is ``__cause__``."""

    def __init__(self, kind, stage, cause):
        super().__init__(f'{stage}: {type(cause).__name__}')
        self.kind, self.stage = kind, stage


@dataclass
class LawbotApp:
    """Runtime state of the web app: profile, retriever, reranker, decree settings and the answer client."""

    profile: deploy.Profile
    retriever: object
    make_llm: Callable[[], LLM]
    reranker: object = None  # None: embedding top TOP_K as is (LAWBOT_RERANKER_ENABLED=0, the default)
    # deploy.DecreeConfig: attach decrees (None: three law articles only, LAWBOT_DECREE_ENABLED=0 by default)
    decree: object = None
    llm_mode: str = 'api'  # 'api': dedicated local generation server; 'external': external generation API.
    settings: object = None  # lawbot.settings.Settings (set by load_app; None for fake apps in tests and evaluation)
    dataset_version: str | None = None
    corpus_release_id: str | None = None
    corpus_manifest: dict | None = None
    articles_sha256: str | None = None
    calculator_dependencies: dict[str, tuple[str, ...]] | None = None
    check_models: Callable[..., Awaitable[None]] | None = None

    @cached_property
    def llm(self) -> LLM:
        """Cache the answer client on first use without loading the model on the server."""
        return self.make_llm()


def system_text(profile):
    return profile.system_file.read_text(encoding='utf-8').strip()


def check_profile_files(p, corpus=None):
    """Check that the profile's article CSV and default system file exist before connecting to the model server.

    Rejects an article CSV that differs from its manifest (count and sha256); only warns when there is no
    manifest (manifest.check).
    """
    files = (p.system_file,) if corpus else (p.articles, p.system_file)
    missing = [str(f) for f in files if not f.is_file()]
    if missing:
        raise RuntimeError(
            f'프로필 {p.name}에 필요한 파일이 없습니다: {", ".join(missing)}. '
            'uv run python -m lawbot.check_deploy로 확인하세요.'
        )
    metadata = manifest.check(corpus.data, corpus.manifest, name=corpus.name) if corpus else manifest.check(p.articles)
    if metadata is None and p.name == 'v5':
        raise RuntimeError(f'매니페스트 없음: {p.articles.name}')
    return metadata


READ_TIMEOUT = 300.0  # Maximum wait between response chunks during a question.


def read_timeout(env=None):
    """LAWBOT_MODEL_READ_TIMEOUT (seconds, default 300): fail when a gap between response chunks exceeds it.

    Applies to query embedding, rerank and generation, so with concurrency 1 a stuck request does not block
    every later question. It does not apply to encoding the article index at startup.
    """
    env = os.environ if env is None else env
    raw = (env.get('LAWBOT_MODEL_READ_TIMEOUT') or str(READ_TIMEOUT)).strip()
    try:
        value = float(raw)
    except ValueError:
        value = 0
    if not value > 0:
        raise ValueError(f'LAWBOT_MODEL_READ_TIMEOUT는 0보다 큰 초: {raw!r}')
    return value


def missing_models(available, p, rr, *, chat_available=None):
    """Check typed embedding/reranking models and separate generation model IDs."""
    have = {(m['id'], m.get('type')) for m in available}
    need = [('embedding', p.emb_model)] + ([('rerank', rr.model)] if rr else [])
    missing = [(kind, mid) for kind, mid in need if (mid, kind) not in have]
    if chat_available is not None and not any(m['id'] == p.model.model for m in chat_available):
        missing.append(('chat', p.model.model))
    return missing


def generation_models(client, *, timeout=None):
    """Read generation model IDs and revisions without requiring residency fields."""
    mark_use()
    import openai

    try:
        options = {} if timeout is None else {'timeout': timeout}
        return [row.model_dump() for row in client.models.list(**options).data]
    except openai.OpenAIError as exc:
        raise convert_error(exc) from exc


def wait_generation_models(client, seconds: float):
    """Read local generation metadata as soon as the server is ready."""

    async def probe():
        async with httpx.AsyncClient(trust_env=False) as http:
            return await Readiness(http, seconds).models(
                f'{str(client.base_url).rstrip("/")}/models', client.api_key, '생성 서버'
            )

    return asyncio.run(probe())


async def wait_for_models(client, generation, seconds: float, on_wait=None):
    """Discover both local servers under one readiness deadline; skip external generation."""
    async with httpx.AsyncClient(trust_env=False) as http:
        readiness = Readiness(http, seconds, on_wait)
        available = await client.probe_models(readiness)
        chat = None if generation is None else await probe_generation(readiness, *generation)
        return available, chat


async def probe_generation(readiness: Readiness, url: str, token: str):
    return await readiness.models(f'{url}/models', token, '생성 서버')


async def probe_runtime_models(cfg):
    """Capture the evaluation preflight snapshot under one readiness deadline."""
    async with httpx.AsyncClient(trust_env=False) as http:
        readiness = Readiness(http, cfg.server_wait)
        url, token = cfg.model_server, cfg.model_token
        health = await readiness.get(
            f'{url}{api.HEALTH_PATH}?runtime=true', token, '모델 서버', ready=lambda data: data.get('ready') is True
        )
        available = await readiness.models(f'{url}{api.MODELS_PATH}', token, '모델 서버')
        chat = None if cfg.llm_external else await readiness.models(f'{cfg.llm_url}/models', cfg.llm_key, '생성 서버')
        return health, available, chat


def _required_revisions(available, chat, profile, reranker):
    required = {('embedding', profile.emb_model)}
    if reranker:
        required.add(('rerank', reranker.model))
    revisions = {
        (row['type'], row['id']): row.get('revision') for row in available if (row.get('type'), row['id']) in required
    }
    if chat is not None:
        revisions[('chat', profile.model.model)] = next(
            row.get('revision') for row in chat if row['id'] == profile.model.model
        )
    return revisions


def _record_embeddings(db, release_id, retriever, profile, decree, revision):
    indexes = [('law', profile.max_seq, retriever.docs[: retriever.n_law], retriever.D)]
    if decree is not None:
        indexes.append(('decree', decree.max_seq, retriever.docs[retriever.n_law :], retriever.D_dec))
    entries = [
        (
            part,
            cache_key(profile.emb_model, limit, docs),
            embedding_metadata(profile.emb_model, limit, docs, vectors, revision),
        )
        for part, limit, docs, vectors in indexes
    ]
    corpus_store.record_embeddings(db, release_id, entries)


def load_app(settings=None, *, cached_index_only=False):
    """Build the LawbotApp for the web app and evaluation: article index (embedded by the model server), reranker
    when enabled, and answer model.

    ``settings``: lawbot.settings.Settings (settings.load() from the current environment when omitted). Invalid
    settings are all reported as SettingsError before connecting to the model server. After waiting for the
    server to become ready, startup is refused when a required model id is missing from /v1/models.
    """
    from lawbot import settings as settings_mod

    cfg = settings or settings_mod.load()
    if cached_index_only and cfg.embed_cache is None:
        raise EmbeddingCacheUnavailable('Evaluation requires a cached index')
    p, rr, dc = cfg.profile, cfg.reranker, cfg.decree
    release = corpus = None
    if cfg.corpus == 'db':
        if cfg.db is None:
            raise ValueError('LAWBOT_CORPUS=db에는 LAWBOT_DB가 필요합니다.')
        release = corpus_store.active_release(cfg.db, p.name)
        corpus = release.combined if dc else release.law
    metadata = check_profile_files(p, corpus)
    url, llm_url, llm_key, external = cfg.model_server, cfg.llm_url, cfg.llm_key, cfg.llm_external
    client = ModelServerClient(url, cfg.model_token)
    wait, limit = cfg.server_wait, request_timeout(cfg.read_timeout)
    mark_use()
    log.info(f'모델 서버 준비 대기 (최대 {wait:g}초)')
    local_generation = None if external else (llm_url, llm_key)
    try:
        available, chat_available = asyncio.run(wait_for_models(client, local_generation, wait))
    except ReadinessError as exc:
        raise ModelServerError(str(exc), exc.status) from None
    last_checked = monotonic()
    model_http = getattr(client, 'http', None)
    if isinstance(model_http, consult_trace.TraceClient):
        model_http.revisions = {row['id']: row.get('revision') for row in available}
    missing = missing_models(available, p, rr, chat_available=chat_available)
    if missing:
        raise RuntimeError(
            '서버에 필요한 모델이 없습니다: '
            + ', '.join(f'{kind} {mid}' for kind, mid in missing)
            + ' (임베딩·리랭크는 모델 서버, chat은 생성 API의 모델 id를 확인하세요)'
        )
    generation_http = (consult_trace.TraceClient if cfg.consult_trace else httpx.Client)(trust_env=external)
    oa = OpenAI(
        base_url=llm_url,
        api_key=llm_key,
        max_retries=0,
        timeout=limit,  # pyright: ignore[reportArgumentType]
        http_client=generation_http,  # pyright: ignore[reportArgumentType]
    )
    if isinstance(generation_http, consult_trace.TraceClient):
        generation_http.revisions = {row['id']: row.get('revision') for row in chat_available or ()}
    revision = embedding_revision(available, p.emb_model)
    expected_revisions = _required_revisions(available, chat_available, p, rr)

    revision_changed = False

    async def check_models(*, force=False, on_wait=None):
        nonlocal last_checked, revision_changed
        if not revision_changed and (force or monotonic() - last_checked >= REVISION_CHECK_INTERVAL):
            advertised, chat = await wait_for_models(client, local_generation, wait, on_wait)
            revision_changed |= bool(missing_models(advertised, p, rr, chat_available=chat)) or (
                _required_revisions(advertised, chat, p, rr) != expected_revisions
            )
            last_checked = monotonic()
        if revision_changed:
            raise ModelServerError('모델 또는 revision이 변경되었습니다. 웹앱을 다시 시작하세요.', 503)

    t0 = time.perf_counter()
    retriever = Retriever(
        Embedder(client, p.emb_model, query_timeout=limit),
        corpus.data if corpus else p.articles,
        max_seq_length=p.max_seq,
        **({'decree_max_seq': dc.max_seq} if dc else {}),
        **(
            {'cache': EmbedCache(cfg.embed_cache, model_revision=revision, read_only=cached_index_only)}
            if cfg.embed_cache
            else {}
        ),
    )
    log.info(
        f'조문 인덱스 {time.perf_counter() - t0:.1f}초 · 법률 {getattr(retriever, "n_law", len(retriever.ids))}개'
        + (f' + 하위법령 {len(retriever.ids) - retriever.n_law}개 (max_seq {dc.max_seq})' if dc else '')
    )
    if release is not None:
        _record_embeddings(cfg.db, release.release_id, retriever, p, dc, revision)
    reranker = Reranker(client, rr.model, rr.candidates, timeout=limit) if rr else None

    def make_llm():
        # Let a missing system prompt surface as a model-load error in the UI.
        return LLM(p.model.model, client=oa, system=system_text(p))

    log.info(
        f'프로필 {p.name} · 조문 {len(retriever.ids)}개 · 리랭커 {rr.model if rr else "꺼짐"} · '
        f'하위법령 {decree_text(dc)} · 생성 {"외부" if external else "로컬"} ({p.model.model})'
    )
    return LawbotApp(
        p,
        retriever,
        make_llm,
        reranker,
        dc,
        'external' if external else 'api',
        cfg,
        (metadata or {}).get('dataset_version'),
        corpus_release_id=release.release_id if release else None,
        corpus_manifest=metadata if release else None,
        articles_sha256=getattr(retriever, 'articles_sha256', None),
        calculator_dependencies=calculator_compatibility(release.combined.data if release else p.articles),
        check_models=check_models,
    )


def decree_text(dc):
    return f'켜짐 (τ {dc.tau:g} · 최대 {dc.k}개)' if dc else '꺼짐'


def count_call(st: Timing, *stages: str) -> None:
    if (counts := st.get('call_counts')) is not None:
        for stage in stages:
            counts[stage] += 1


def retrieve(app, question, k, st: Timing) -> tuple[list[Hit], list[Hit]]:
    """Return the top k statutory articles and any attached decrees.

    Use embedding rank when reranking is disabled; otherwise rerank the embedding
    candidates. Propagate reranker errors so the UI reports a failure rather than
    showing articles selected by a different ranking method without notice.

    Record elapsed seconds in st['search'] and, when run, st['rerank'].
    Decree retrieval leaves statutory ranking unchanged and records
    decree_search and decree_rerank (seconds), n_decree (attachment count),
    and decree_candidates (all scored decree candidates) in st.
    """
    st['_stage'] = 'search'
    t0 = time.perf_counter()
    count_call(st, 'embedding', 'search')
    with consult_trace.stage('search', query=question) as step:
        candidates = app.retriever.search(question, k=k if app.reranker is None else app.reranker.candidates)
        st['search'] = time.perf_counter() - t0
        if step is not None:
            step.update(candidates=candidates, elapsed_s=st['search'])
    if app.reranker is None:
        return candidates, []
    st['_stage'] = 'rerank'
    t1 = time.perf_counter()
    count_call(st, 'rerank')
    with consult_trace.stage('rerank', query=question) as step:
        hits = app.reranker.rerank(question, candidates, top_k=k)
        st['rerank'] = time.perf_counter() - t1
        if step is not None:
            step.update(selected=hits, elapsed_s=st['rerank'])
    if getattr(app, 'decree', None) is None:
        return hits, []
    return hits, retrieve_decrees(app, question, hits[0]['law'], st)


def retrieve_decrees(app, question, top1_law, st: Timing) -> list[Hit]:
    """Decree candidate search -> reranking (scores all candidates) -> filter. Returns the attached list (evaluation also reads st['decree_candidates'])."""
    dc = app.decree
    st['_stage'] = 'search'
    t0 = time.perf_counter()
    count_call(st, 'embedding', 'search')
    with consult_trace.stage('decree_search', query=question) as step:
        cands = app.retriever.search_decrees(question, k=dc.candidates)
        st['decree_search'] = time.perf_counter() - t0
        if step is not None:
            step.update(candidates=cands, elapsed_s=st['decree_search'])
    st['_stage'] = 'rerank'
    t1 = time.perf_counter()
    count_call(st, 'rerank')
    with consult_trace.stage('decree_rerank', query=question) as step:
        scored = app.reranker.rerank(question, cands, top_k=len(cands))
        st['decree_rerank'] = time.perf_counter() - t1
        att = decree_filter.attach(scored, top1_law, dc.tau, dc.k)
        st['decree_candidates'], st['n_decree'] = scored, len(att)
        if step is not None:
            step.update(ranked=scored, attached=att, elapsed_s=st['decree_rerank'])
    return att


def _model_hits(retriever, law_hits: list[Hit], decree_hits: list[Hit], st: Timing) -> list[Hit]:
    """Interleave definitions without changing statutory or decree retrieval."""
    st['n_definitions'] = 0
    hits = law_hits + decree_hits
    links = getattr(retriever, 'definition_links', None)
    if links is None:
        return hits
    matches = [links.for_article(hit['law'], hit['article_id']) for hit in law_hits[:TOP_K]]
    if not any(matches):
        return hits

    provided = {(hit['law'], hit['article_id']) for hit in hits}
    attached: set[tuple[str, str, str]] = set()
    context: list[Hit] = []
    for hit, items in zip(law_hits, matches):
        context.append(hit)
        for item in items:
            article = (item.law, item.article_id)
            key = (*article, item.number)
            if article in provided or key in attached:
                continue
            attached.add(key)
            context.append(
                Hit(
                    law=item.law,
                    article_id=item.article_id,
                    title=item.title,
                    doc=f'{item.law} {item.article_id}({item.title})\n{item.text}',
                    definition_item=item.number,
                )
            )
    st['n_definitions'] = len(attached)
    context.extend(hits[len(matches) :])
    return context


def log_timing(st):
    """One line of per-stage timings per question (question text is not logged)."""
    parts = [
        f'{name} {st[key]:.2f}s'
        for name, key in (
            ('검색', 'search'),
            ('리랭킹', 'rerank'),
            ('하위법령 검색', 'decree_search'),
            ('하위법령 리랭킹', 'decree_rerank'),
            ('첫 토큰', 'ttft'),
            ('첫 글자', 'first_text'),
            ('완료', 'total'),
        )
        if st.get(key) is not None
    ]
    log.info(f'{st["model"]} · ' + ' · '.join(parts))


# ---- Request log (JSONL) ----
# one line per question: per-stage time, tokens, status and error type. Question and answer text are never stored (same policy as console and model server logs)
# default logs/requests-YYYY-MM.jsonl (monthly, gitignored). LAWBOT_REQUEST_LOG names a single file; an empty value disables logging
REQUEST_LOG_DIR = ROOT / 'logs'  # default: requests-YYYY-MM.jsonl in this folder (monthly)


def month():
    return time.strftime('%Y-%m')


def log_file(path):
    """Configured path -> file to use now (this month's file for the default folder)."""
    return path / f'requests-{month()}.jsonl' if path == REQUEST_LOG_DIR else path


MS_FIELDS = ('search', 'rerank', 'decree_search', 'decree_rerank', 'load', 'ttft', 'first_text', 'total')


def request_log_path(env=None):
    env = os.environ if env is None else env
    value = env.get('LAWBOT_REQUEST_LOG')
    if value is None:
        return REQUEST_LOG_DIR
    return Path(value).expanduser() if value.strip() else None


def error_type(e, stage):
    """Classify an error (shared by logs and user messages). ``stage``: the failing stage, 'search', 'rerank', 'load' or 'generation'.

    model_server: embedding/rerank or generation connection failure, authentication failure (401), or unavailable (503).
    model_server_busy: generation queue full (503 with error.type server_busy).
    model_load: answer model failed to load (missing or malformed model folder on the server = ModelLoadError, or a missing system file in the web app).
    config: model id unknown to the server (404).
    model_server_timeout: a gap between response chunks exceeded LAWBOT_MODEL_READ_TIMEOUT while answering.
    """
    if isinstance(e, ModelServerTimeout):
        return 'model_server_timeout'
    if isinstance(e, ModelServerError) and e.status == 503 and e.kind == 'server_busy':
        return 'model_server_busy'
    if isinstance(e, ConnectionError) or (isinstance(e, ModelServerError) and e.status in (401, 503)):
        return 'model_server'
    if isinstance(e, ModelLoadError):
        return 'model_load'
    if isinstance(e, ModelServerError) and e.status == 404:
        return 'config'
    return 'model_load' if stage == 'load' else stage


def request_record(app, st, status, error):
    """Build the request log record of one answer: timings, token counts, citation checks and errors."""
    rec = {
        'ts': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'request_id': st['request_id'],
        'mode': getattr(app, 'llm_mode', 'api'),
        'caller': Path(sys.argv[0]).name,
        'profile': app.profile.name,
        'corpus_release_id': getattr(app, 'corpus_release_id', None),
        'model': st['model'],
        'reranker': app.reranker is not None,
        'decree': getattr(app, 'decree', None) is not None,
        'n_decree': st.get('n_decree'),
        'n_definitions': st.get('n_definitions'),
    }
    rec |= {f'{k}_ms': None if st.get(k) is None else round(st[k] * 1000) for k in MS_FIELDS}
    rec |= {k: st.get(k) for k in ('prompt_tokens', 'gen_tokens', 'peak_gb', 'finish')}
    rec |= {k: st.get(k) for k in ('refused', 'n_cited', *CITE_FIELDS)}
    rec |= {f'concl_{k}': st.get(f'concl_{k}') for k in CITE_FIELDS}
    rec |= st.get('clarify_metrics', {'clarify_status': 'skipped'})
    if 'answer_verdict' in st:
        rec['answer_verdict'] = st['answer_verdict']
    rec |= st.get('calculation_metrics', {})
    if 'failure' in st:
        rec['failure'] = st['failure']
    if 'call_counts' in st:
        rec['call_counts'] = st['call_counts']
    if 'trace_status' in st:
        rec['trace_status'] = st['trace_status']
    if 'trace_error' in st:
        rec['trace_error'] = st['trace_error']
    return rec | {'status': status, 'error_type': error}


CITE_VERDICTS = ('ok', 'outside', 'wrong_law', 'nonexistent', 'ambiguous')
CITE_FIELDS = tuple(f'cite_{v}' for v in CITE_VERDICTS)


def answer_check(app, raw, hits, *, verified=frozenset(), trace_result=None):
    """Answer summary for the request log (counts only, no content): refusal flag, citation count and counts per citation.check verdict.

    All articles follow the retriever. A failed check never blocks the answer (values are left empty).
    """
    try:
        from lawbot import citation

        articles = citation.article_keys(app.retriever)
        cites = citation.check(citation.citations(raw), hits, articles)
        review = review_answer(raw, hits, articles, verified=verified)
        conclusion = review.conclusion_cites
        if trace_result is not None:
            trace_result.update(
                conclusion=[asdict(item) for item in conclusion],
                grounds=[asdict(item) for item in review.ground_cites],
                refused=review.refused,
            )
        counts = {v: sum(c.verdict == v for c in conclusion) for v in CITE_VERDICTS}
        verdicts = [v for _, _, v, _ in cites]
        return (
            {'refused': citation.refused(raw), 'n_cited': len(cites)}
            | {f'cite_{v}': verdicts.count(v) for v in CITE_VERDICTS}
            | {f'concl_cite_{v}': n for v, n in counts.items()}
        )
    except Exception as exc:
        if trace_result is not None:
            trace_result['error_type'] = type(exc).__name__
        return {}


# keep lines from concurrent questions (LAWBOT_CHAT_CONCURRENCY, evaluation --concurrency) from interleaving
LOG_LOCK = threading.Lock()


def log_request(app, st, status, error=None):
    """Write one JSONL line. A failed write never blocks the answer and only warns on the console.

    The path comes from the app's settings (the current environment for fake apps).
    """
    cfg = getattr(app, 'settings', None)
    path = cfg.request_log if cfg is not None else request_log_path()
    if path is None:
        return
    path = log_file(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with LOG_LOCK, path.open('a', encoding='utf-8') as f:
            f.write(json.dumps(request_record(app, st, status, error), ensure_ascii=False, default=str) + '\n')
    except OSError as e:
        log.warning(f'경고: 요청 로그를 쓰지 못했습니다 ({path}: {type(e).__name__})')


def active_calculators(app) -> dict[str, tuple[str, ...]]:
    """Require matching law text in the active and loaded corpora."""
    configured = getattr(app, 'calculator_dependencies', None) or {}
    cfg = getattr(app, 'settings', None)
    if cfg is None:
        return configured
    current = (
        database_calculator_compatibility(cfg.db, app.profile.name)
        if cfg.corpus == 'db'
        else calculator_compatibility(app.profile.articles)
    )
    return {
        name: tuple(dict.fromkeys((*loaded, *current[name]))) for name, loaded in configured.items() if name in current
    }


def ask(
    app,
    question,
    k=TOP_K,
    *,
    request_id=None,
    report=None,
    calculation_candidate=False,
    clarify=False,
    trace=False,
):
    """Stream a consultation; an opt-in 'clarify' event ends it before the writer."""
    return _answer(app, question, k, request_id, report, calculation_candidate, clarify, trace, None)


def answer_after_clarification(
    app, question, hits, clarify_question, reply, *, request_id=None, report=None, trace=False
):
    """Write the answer from the same context, without retrieval or another decision."""
    suffix = f'\n\n[확인 질문]\n{clarify_question}\n\n[사용자 답]\n{reply}'
    return write_from_context(app, question, hits, suffix=suffix, request_id=request_id, report=report, trace=trace)


def write_from_context(app, question, hits, *, suffix='', request_id=None, report=None, trace=False):
    """Run only the writer with already provided articles."""
    return _answer(app, question, TOP_K, request_id, report, False, False, trace, hits, suffix)


def request_timing(app, request_id: str) -> Timing:
    """Initialize request metrics, including for questions rejected before model work."""
    return {
        'model': app.profile.model.key,
        'load': None,
        'request_id': request_id,
        'call_counts': dict.fromkeys(('embedding', 'search', 'rerank', 'llm'), 0),
    }


def _answer(app, question, k, request_id, report, calculation_candidate, clarify, trace, provided, suffix=''):
    """Share writer streaming, measurements and error handling for initial and resumed answers."""
    t0 = time.perf_counter()
    request_id = request_id or uuid.uuid4().hex[:12]
    st = request_timing(app, request_id)

    def record(status, error=None):
        if report is None:
            log_request(app, st, status, error)
        else:
            report(st, status, error)

    stage, logged = 'search', False
    try:
        # pass the request id to the model server as a header (set again per stage: the web app calls the generator's next() from a different thread context each time)
        REQUEST_ID.set(request_id)
        if calculation_candidate:
            stage = 'router'
            route_started = time.perf_counter()
            router_usage: dict[str, int] = {}
            st['calculation_metrics'] = router_usage
            llm = app.llm
            classify = getattr(llm, 'route_calculation', None)
            if isinstance(llm, LLM):
                classify = partial(llm.route_calculation, metrics=router_usage)
            if classify is not None:
                if 'call_counts' in st:
                    st['call_counts']['router'] = 0
                count_call(st, 'router')
            with consult_trace.stage('router', query=question) as step:
                routing = route_calculation(question, classify, lambda: active_calculators(app))
                route_ms = (time.perf_counter() - route_started) * 1000
                payload = routing.payload
                if step is not None:
                    step.update(routing=payload, reason=routing.reason, elapsed_ms=route_ms)
            is_lookup = payload['status'] == 'lookup'
            st['calculation_metrics'] = {
                'calculator': payload['calculator'],
                'calculation_status': 'none' if is_lookup else payload['status'],
                'router_reason': routing.reason,
                'router_ms': routing.elapsed_ms,
                'router_validation_ms': round(max(0, route_ms - (routing.elapsed_ms or 0)), 3),
                'calculation_check': 'not_run',
                **router_usage,
            }
            if not is_lookup:
                st['_calculation'] = payload
                suffix = prompt_suffix(payload)
                st['calculation_metrics']['calculation_event_ms'] = round((time.perf_counter() - t0) * 1000, 3)
                yield 'calculation', [], '', st
            stage = 'search'
            REQUEST_ID.set(request_id)
        if provided is None:
            law_hits, decree_hits = retrieve(app, question, k, st)
            with consult_trace.stage('definitions') as step:
                hits = _model_hits(app.retriever, law_hits, decree_hits, st)
                if step is not None:
                    step.update(provided=hits, definitions=st.get('n_definitions'), decrees=decree_hits)
        else:
            hits = provided
            st['n_decree'] = sum(decree_filter.is_decree(h) for h in hits)
            st['n_definitions'] = sum('definition_item' in h for h in hits)
        if trace:
            st['_provided_hits'] = hits
        stage = 'load'
        llm = app.llm
        stage = 'generation'
        if clarify and '_calculation' not in st:
            REQUEST_ID.set(request_id)
            started = time.perf_counter()
            with consult_trace.stage('clarify') as step:
                decision, attempts, metrics = llm.clarify(question, hits)
                st['_clarify_attempts'] = attempts
                st['clarify_metrics'] = metrics | {'clarify_ms': round((time.perf_counter() - started) * 1000, 3)}
                if step is not None:
                    step.update(decision=decision, attempts=attempts, metrics=st['clarify_metrics'])
            if decision is not None and decision['ask']:
                st['total'] = time.perf_counter() - t0
                log_timing(st)
                record('ok')
                logged = True
                followup = decision['question']
                yield 'clarify', hits, mark_unverified(followup, check_spans(followup, hits)), st
                return
        st['_system'] = getattr(llm, 'system', None)
        raw, last, t_gen = '', None, time.perf_counter()
        REQUEST_ID.set(request_id)
        count_call(st, 'llm')
        options: dict[str, Any] = {'suffix': suffix} if suffix else {}
        if trace:
            st['_writer_messages'] = []
            options['capture_messages'] = st['_writer_messages']
        with consult_trace.stage('writer', provided=hits) as step:
            stream = iter(llm.stream(question, hits, **options))
            try:
                for r in stream:
                    if last is None:
                        st['ttft'] = time.perf_counter() - t_gen
                    last = r
                    if r.text and not raw:
                        st['first_text'] = time.perf_counter() - t0
                    raw += r.text
                    yield 'generate', hits, raw, st
            finally:
                if step is not None:
                    step['raw'] = raw
                if (close := getattr(stream, 'close', None)) is not None:
                    close()
            st['total'] = time.perf_counter() - t0
            for name, attr in (
                ('tps', 'generation_tps'),
                ('prompt_tokens', 'prompt_tokens'),
                ('prompt_tps', 'prompt_tps'),
                ('gen_tokens', 'generation_tokens'),
                ('peak_gb', 'peak_memory'),
                ('finish', 'finish_reason'),
            ):
                st[name] = getattr(last, attr, None)
            if step is not None:
                step.update(
                    {
                        key: st.get(key)
                        for key in ('ttft', 'first_text', 'total', 'prompt_tokens', 'gen_tokens', 'finish')
                    }
                )
        with consult_trace.stage('citation') as step:
            st |= cast(
                Timing,
                answer_check(
                    app,
                    raw,
                    hits,
                    verified=calculator_evidence(st.get('_calculation', {})),
                    trace_result=step,
                ),
            )
        if (payload := st.get('_calculation')) and payload['status'] == 'calculated':
            st.setdefault('calculation_metrics', {})['calculation_check'] = check_conclusion(raw, payload)
        log_timing(st)
        record('ok')
        logged = True
        yield 'done', hits, raw, st
    except GeneratorExit, InferenceControlError:
        if not logged:
            st['total'] = time.perf_counter() - t0
            record('cancelled')
            logged = True
        raise
    except Exception as e:
        if stage == 'search':
            stage = st.get('_stage', 'search')  # failed in law/decree retrieval ('search') or reranking ('rerank')
        kind = error_type(e, stage)
        st['failure'] = failure_fields(stage, e, request_id)
        if not logged:
            st['total'] = time.perf_counter() - t0
            record('error', kind)
        raise AskError(kind, stage, e) from e
