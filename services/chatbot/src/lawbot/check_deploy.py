"""Deployment check: ``uv run python -m lawbot.check_deploy``.

Checks the article CSV, manifest, system prompt, retrieval settings and port the web app will use, then
connects to the model server to confirm the required model ids are served. Model folders (quantization,
adapters, tokenizer) are checked on the model server side: ``uv run python -m lawbot_model_server.check``.
Exits with status 1 when any check fails.
"""
# pyright: reportAttributeAccessIssue=false, reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# the pyright line above: pandas stubs wrongly infer filter results as ndarray; other checks in this file still apply

import argparse
import asyncio
import hashlib
import os
import sys
from io import BytesIO

import pandas as pd

from lawbot import corpus_store, deploy, envfile, manifest, security, service, settings
from lawbot.calc_corpus import calculator_report
from lawbot.db.migrate import startup_path
from lawbot.deploy import get_profile
from lawbot_common.llm_endpoint import endpoint
from lawbot_common.model_use import mark_use
from lawbot_common.readiness import ReadinessError

# number of law articles when there is no manifest (with a manifest, its law count; lawbot-reindex updates it)
EXPECTED_ARTICLES = 415
# decree counts in the v4 812-article CSV when decree attachment is on
EXPECTED_DECREE = {'시행령': 273, '시행규칙': 124}
DECREE_COLUMNS = {'kind', 'parent_law', 'article_no'}
COLUMNS = {'law', 'article_id', 'title', 'deleted', 'text'}
ARTICLE_NO = (
    # article number; supplementary special-case rows are '부칙<제N호>제M조' (lawbot-build-articles)
    r'(?:부칙<제\d+호>)?제\d+조(?:의\d+)?'
)


def _read_articles(articles):
    return pd.read_csv(BytesIO(articles) if isinstance(articles, bytes) else articles, encoding='utf-8-sig')


def check_articles(p, out, part=None):
    """Check the article CSV: required columns, expected law article count, duplicates and the manifest sha256."""
    if part is None and not p.articles.is_file():
        return out.append(('FAIL', f'조문 CSV 없음: {p.articles}'))
    articles = part.data if part else p.articles
    law = _read_articles(articles)
    missing = COLUMNS - set(law.columns)
    if missing:
        return out.append(('FAIL', f'조문 CSV 열 없음 {sorted(missing)} (있는 열: {list(law.columns)})'))
    live = law[law['deleted'] == 0]
    key = ['law', 'article_id']
    dup = live[live.duplicated(key, keep=False)]
    # the retriever indexes only kind == law rows as laws
    n_law = int((live['kind'] == '법률').sum()) if 'kind' in live else len(live)
    m = part.manifest if part else manifest.load(p.articles)
    expected = ((m or {}).get('articles_by_kind') or {}).get(manifest.DEFAULT_KIND, EXPECTED_ARTICLES)
    n_ok = n_law == expected
    if 'kind' in live:  # v4 812-article CSV (with decrees attached)
        out.append(
            (
                'OK' if n_ok else 'FAIL',
                f'비삭제 법률 조문 {n_law}개 (기대 {expected}) · '
                f'전체 {len(live)}개 · sha256 {manifest.sha256(articles)[:12]}',
            )
        )
    else:
        out.append(
            (
                'OK' if n_ok else 'FAIL',
                f'비삭제 조문 {len(live)}개 (기대 {expected}) · sha256 {manifest.sha256(articles)[:12]}',
            )
        )
    if len(dup):
        out.append(('FAIL', f'중복 조문 {len(dup)}행: {dup[key].head().values.tolist()}'))
    nums = live['article_no'] if 'article_no' in live else live['article_id']  # same rule as the retriever
    bad = nums[~nums.astype(str).str.fullmatch(ARTICLE_NO)]
    # numbers already prefixed with a law name would repeat the name in search documents and citation checks
    if len(bad):
        out.append(
            (
                'FAIL',
                f"조문 번호가 '제N조' 형식이 아님 {len(bad)}행: {bad.head().tolist()} "
                '(법령명이 들어 있으면 번호만 담은 article_no 열 추가)',
            )
        )
    out.append(('INFO', f'법령별 조문 수: {live["law"].value_counts().to_dict()}'))


def check_decree(p, out, release=None, *, skip_articles=False):
    """Decree attachment settings and the v4 812-article CSV.

    Checks counts by kind, parent_law, and that the 415 law rows equal the 415-article CSV (so law retrieval is unchanged).
    """
    try:
        dc = deploy.decree(p)
    except ValueError as e:
        return out.append(('FAIL', f'하위법령 설정: {e}'))
    if dc is None:
        return out.append(('INFO', '시행령·시행규칙 첨부 꺼짐 (LAWBOT_DECREE_ENABLED=1이면 812조문 CSV도 검사)'))
    part = release.combined if release else None
    source = 'DB 코퍼스 확인 실패' if skip_articles else f'조문 CSV {part.name if part else p.articles.name}'
    out.append(
        (
            'OK',
            f'시행령·시행규칙 첨부 켜짐: τ {dc.tau:g} · 최대 {dc.k}개 · 후보 {dc.candidates}개 · '
            f'인코딩 max_seq {dc.max_seq} · {source}',
        )
    )
    if skip_articles or (part is None and not p.articles.is_file()):
        return
    law = _read_articles(part.data if part else p.articles)
    missing = DECREE_COLUMNS - set(law.columns)
    if missing:
        return out.append(
            ('FAIL', f'하위법령 CSV 열 없음 {sorted(missing)}: LAWBOT_{p.name.upper()}_DECREE_ARTICLES 확인')
        )
    live = law[law['deleted'] == 0]
    got = live.loc[live['kind'] != '법률', 'kind'].value_counts().to_dict()
    m = part.manifest if part else manifest.load(p.articles)
    by_kind = (m or {}).get('articles_by_kind') or {}
    expected = {
        k: v for k, v in by_kind.items() if k != manifest.DEFAULT_KIND
    } or EXPECTED_DECREE  # updated data uses the manifest counts
    out.append(('OK' if got == expected else 'FAIL', f'하위법령 조문 {got} (기대 {expected})'))
    laws = set(live.loc[live['kind'] == '법률', 'law'])
    orphan = live[(live['kind'] != '법률') & ~live['parent_law'].isin(laws)]
    out.append(
        (
            'OK' if orphan.empty else 'FAIL',
            '하위법령 parent_law '
            + (
                '모두 검색 범위의 법률 중 하나'
                if orphan.empty
                else f'법률에 없음 {len(orphan)}행: {orphan["article_id"].head().tolist()}'
            ),
        )
    )
    if release:
        base, base_name = release.law.data, release.law.name
    else:
        base, _ = deploy.article_paths(p.name)
        if not base.is_file():
            return
        base_name = base.name
    cols = ['law', 'article_no', 'title', 'text']
    a = live.loc[live['kind'] == '법률', cols].reset_index(drop=True)
    b = _read_articles(base).query('deleted == 0')[cols].reset_index(drop=True)
    same = a.equals(b)
    out.append(
        (
            'OK' if same else 'FAIL',
            f'법률 조문이 {base_name}와 '
            + ('같음 (법률 검색·임베딩 그대로)' if same else '다름: 하위법령을 켜면 법률 검색 결과가 바뀔 수 있음'),
        )
    )


def check_manifest(p, out, part=None):
    """Check that the article CSV matches its manifest (article count and sha256).

    The web app (load_app) refuses to start on FAIL.
    """
    if part is None and not p.articles.is_file():
        return  # check_articles reports FAIL
    m = part.manifest if part else manifest.load(p.articles)
    if m is None:
        return out.append(('FAIL' if p.name == 'v5' else 'WARN', f'매니페스트 없음: {manifest.path_for(p.articles)}'))
    out.append(('INFO', f'매니페스트: {manifest.describe(m)}'))
    out.extend(manifest.verify(part.data if part else p.articles, m))


def check_system_file(name, f, out):
    if not f.is_file():
        return out.append(('FAIL', f'{name} system 파일 없음: {f}'))
    text = f.read_text(encoding='utf-8').strip()
    if not text:
        return out.append(('FAIL', f'{name} system 파일이 비어 있습니다: {f}'))
    out.append(
        (
            'OK',
            f'{name} system {len(text)}자 · sha256 {hashlib.sha256(text.encode()).hexdigest()[:12]} · '
            f'첫 줄: {text.splitlines()[0][:60]}',
        )
    )


def check_system(p, out):
    check_system_file(p.model.label, p.system_file, out)


def check_reranker(p, out):
    """Reranker settings (when enabled, candidate count and model id; model folders are checked by the model server)."""
    try:
        rr = deploy.reranker(p)
    except ValueError as e:
        return out.append(('FAIL', f'리랭커 설정: {e}'))
    if rr is None:
        return out.append(('INFO', '리랭커 꺼짐 (LAWBOT_RERANKER_ENABLED=1이면 모델 서버의 리랭커 모델도 확인)'))
    out.append(
        (
            'OK' if rr.candidates >= service.TOP_K else 'FAIL',
            f'리랭커 {rr.model}: 후보 {rr.candidates}개 → {service.TOP_K}개 (v4 실험 10개)',
        )
    )


def check_models(p, out):
    out.append(('INFO', f'임베딩 {p.emb_model} · 조문 인코딩 max_seq_length {p.max_seq}'))
    out.append(('INFO', f'{p.model.label}: 모델 {p.model.model}'))


def check_ports(out):
    try:
        security.server_port()
    except ValueError as e:
        out.append(('FAIL', f'웹앱 포트 설정: {e}'))
    else:
        out.append(('OK', '웹앱 주소 설정 확인'))


def check_model_server(p, out, *, wake=False):
    """Check both endpoints without inference. Only an explicit deploy wake marks use."""
    try:
        url = security.model_server_url()
    except ValueError:
        return out.append(('FAIL', '모델 서버 주소: LAWBOT_MODEL_SERVER 형식 오류'))
    if url is None:
        return out.append(('FAIL', '모델 서버 주소 없음: .env에 LAWBOT_MODEL_SERVER와 LAWBOT_MODEL_TOKEN을 적으세요'))
    try:
        llm_url, llm_key, external = endpoint()
    except (ValueError, RuntimeError) as e:
        return out.append(('FAIL', f'생성 API 설정: {e}'))
    try:
        token = security.model_token(min_len=16)
        wait = service.server_wait() if wake else 0
    except (RuntimeError, ValueError) as exc:
        return out.append(('FAIL', str(exc)))
    if wake:
        mark_use()
    client = service.ModelServerClient(url, token)
    try:
        available, chat_available = asyncio.run(
            service.wait_for_models(client, None if external else (llm_url, llm_key), wait)
        )
    except ReadinessError as exc:
        return out.append(('FAIL', str(exc)))
    out.append(('OK', '모델 서버 접속·토큰 확인'))
    out.append(('OK', f'생성 API: {"외부" if external else "로컬"}'))
    try:
        rr = deploy.reranker(p)
    except ValueError:  # check_reranker reports FAIL
        rr = None
    missing = service.missing_models(available, p, rr, chat_available=chat_available)
    out.extend(
        ('FAIL', f'{"생성 API" if kind == "chat" else "모델 서버"}에 {kind} 모델 {mid} 없음') for kind, mid in missing
    )
    if not missing and (external or chat_available is not None):
        out.append(('OK', '필요한 모델이 각 서버에 모두 있음'))
    out.append(
        (
            'INFO',
            '모델 서버: '
            + ', '.join(f'{m["id"]}({m.get("type")}{", 상주" if m.get("loaded") else ""})' for m in available),
        )
    )


def run(*, wake=False):
    """Run every deployment check and return the (level, message) lines; ``wake`` starts the model server first."""
    p = get_profile()
    out = [('INFO', f'프로필 {p.name}: {p.title}')]
    model_checks = []
    if wake:
        check_model_server(p, model_checks, wake=True)
    release = part = db = None
    corpus_unavailable = False
    try:
        if settings.corpus_mode(os.environ) == 'db':
            db = startup_path(os.environ['LAWBOT_DB'].strip())
            release = corpus_store.active_release(db, p.name)
            part = release.combined if deploy.decree_enabled() else release.law
    except (OSError, RuntimeError, ValueError) as exc:
        corpus_unavailable = True
        out.append(('FAIL', f'DB 코퍼스: {exc}'))
    else:
        check_articles(p, out, part)
        check_manifest(p, out, part)
    corpus_ok = not any(level == 'FAIL' for level, _ in out)
    check_system(p, out)
    check_models(p, out)
    check_reranker(p, out)
    decree_start = len(out)
    check_decree(p, out, release, skip_articles=corpus_unavailable)
    if release and part:
        corpus_ok = corpus_ok and not any(level == 'FAIL' for level, _ in out[decree_start:])
        metadata = part.manifest
        out.append(
            (
                'PASS' if corpus_ok else 'FAIL',
                f'코퍼스 릴리스 {release.release_id} · 데이터 버전 {metadata["dataset_version"]} · '
                f'sha256 {metadata["articles_sha256"][:12]} · 비삭제 조문 {metadata["articles_total"]}개',
            )
        )
    out.extend(calculator_report(None if corpus_unavailable else (release.combined.data if release else p.articles)))
    check_ports(out)
    if not wake:
        check_model_server(p, model_checks)
    out.extend(model_checks)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description='조문·웹앱 설정과 모델 서버 준비 점검')
    parser.add_argument('--wake', action='store_true', help='사용을 표시하고 모델 서버 준비를 기다림')
    args = parser.parse_args(argv)
    envfile.load()
    out = run(wake=args.wake)
    for level, msg in out:
        print(f'[{level:4}] {msg}')
    sys.exit(1 if any(level == 'FAIL' for level, _ in out) else 0)


if __name__ == '__main__':
    main()
