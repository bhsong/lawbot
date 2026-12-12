"""UI text, article card groups and the metrics line (web.py sends them to the screen).

This module does not import the web server (fastapi); tests/test_web.py checks this.
"""

import os

from lawbot import manifest
from lawbot.decree import is_decree
from lawbot.security import instance_name

EXAMPLES = [
    '해고 예고 없이 갑자기 해고되면 어떻게 하나요?',
    '최저임금보다 적게 주기로 한 근로계약은 효력이 있나요?',
    '육아휴직을 썼다고 불이익을 줘도 되나요?',
]
V5_EXAMPLES = [
    '연장근로 수당을 지급하는 대신 휴가를 주려면 어떤 절차가 필요한가요?',  # P07 seed Q1314, exact source text
    EXAMPLES[0],
    '총급여 5천만 원, 본인 병원비 300만 원, 실손보험금 100만 원이면 의료비 세액공제액은 얼마인가요?',
]
EMPTY = '답변을 생성하지 못했습니다. 다시 질문해 주세요.'
# messages starting with '⏳' are excluded from first-character timing (UI latency measurement)
WRITING = '⏳ 답변을 쓰는 중…'
ANSWER_NOTICES = {
    'missing_citation': '답변에 인용한 근거 조문이 없어 답변을 확정하지 못했습니다. 검색된 조문을 참고해 주세요.',
    'truncated': '답변이 최대 길이에서 잘렸습니다. 질문을 좁혀 다시 물어봐 주세요.',
    'calculation_mismatch': '답변의 숫자가 계산 결과와 달라 설명을 보류했습니다. 계산 카드를 확인해 주세요.',
    'calculation_missing': '답변에서 계산 결과의 숫자를 확인하지 못했습니다. 계산 카드를 확인해 주세요.',
}
DISCLAIMER = '법률 자문이 아닌 참고용 답변입니다.'
CITED_LABEL = '✅ 답변에서 인용한 조문'
# user messages for errors in retrieval, reranking and generation (request-log error_type -> message)
STAGE_ERRORS = {
    'search': '조문을 검색하지 못했습니다',
    'rerank': '조문 순위를 매기지 못했습니다',
    'generation': '답변을 생성하지 못했습니다',
}


def source_title(h):
    """Prefix decrees with 〔시행령〕 or 〔시행규칙〕 to tell them apart from law cards."""
    tag = f'〔{h["kind"]}〕 ' if is_decree(h) else ''
    return f'{tag}{h["law"] + " " if "law" in h else ""}{h["article_id"]} {h["title"]}'


def source_scores(h):
    where = '하위법령 임베딩' if is_decree(h) else '임베딩'
    return f'유사도 {h["score"]:.3f}' + (
        f' · 리랭커 {h["rerank_score"]:.3f} ({where} {h["emb_rank"]}위)' if 'rerank_score' in h else ''
    )


def source_body(h):
    return h['doc'].split('\n', 1)[1]


def source_groups(hits, cited=None, refused=False):
    """Group the article cards on the right as [(title or None, expanded, articles)].

    With ``cited`` (hits cited in the answer), cited articles come first and expanded, the rest collapsed after
    them. While generating (cited=None) or when no citation was found, everything is expanded so the user can
    check. The hits order (laws, then attached decrees) is kept within each group.
    """
    hits = [h for h in hits if 'definition_item' not in h]
    if not refused and not cited:
        return [(None, True, hits)]
    used = [h for h in hits if h in (cited or [])]
    rest = [h for h in hits if h not in used]
    groups = []
    if used:
        groups.append((CITED_LABEL, True, used))
    if rest:
        groups.append(('검색됐지만 답변에 쓰지 않은 조문' if refused else '검색만 된 조문', False, rest))
    return groups


def data_notice(app):
    """Show the reference date of the corpus used by the web app."""
    m = manifest.for_app(app)
    kinds = manifest.kinds_text(m)  # with decrees on: '법률 415 · 시행령 273 · 시행규칙 124'
    return (
        f'법령 기준일 {m["reference_date"]} (데이터 {m["dataset_version"]}{" · " + kinds if kinds else ""})'
        if m
        else '법령 기준일: 확인되지 않음 (데이터 매니페스트 없음)'
    )


def searching_stats(app):
    """Processing stages right after a question (retrieval -> reranking -> decrees -> generation)."""
    return (
        '⏳ 조문 검색'
        + (' → 리랭킹' if app.reranker else '')
        + (' → 시행령·시행규칙' if getattr(app, 'decree', None) is not None else '')
        + ' 중…'
    )


def fmt_stats(label, stage, st):
    """Metric cells: server-side times (browser rendering delay not included)."""
    parts = [label, f'검색 {st["search"]:.2f}초']
    if 'rerank' in st:
        parts.append(f'리랭킹 {st["rerank"]:.2f}초')
    if 'decree_rerank' in st:
        parts.append(f'시행령·시행규칙 {st["decree_search"] + st["decree_rerank"]:.2f}초 ({st["n_decree"]}개 첨부)')
    if 'ttft' in st:
        parts.append(f'첫 토큰 {st["ttft"]:.1f}초')
    if 'first_text' in st:
        parts.append(f'첫 글자 {st["first_text"]:.1f}초')
    if stage == 'done':
        if st.get('tps'):
            parts.append(f'{st["tps"]:.1f} tok/s')
        parts.append(f'완료 {st["total"]:.1f}초')
        if st.get('finish') == 'length':
            parts.append('⚠ 최대 길이에서 잘림')
    else:
        parts.append('✍️ 답변 생성 중…')
    return ' · '.join(parts)


def error_message(kind, cause, spec):
    """ask error kind (request-log error_type) -> user message. None for settings errors and other kinds without a message."""
    name = type(cause).__name__
    if kind == 'model_server_timeout':
        return f'모델 서버 응답이 없습니다 ({name}). 잠시 뒤 다시 질문하세요.'
    if kind == 'model_server_busy':
        return '모델 서버가 바쁩니다 (대기 중인 질문이 많음). 잠시 뒤 다시 질문하세요.'
    if kind == 'model_server':  # Embedding/rerank or generation connection, authentication, or readiness failure.
        return (
            f'모델 서버가 준비되지 않았습니다 ({name}). 잠시 뒤 다시 질문하고, 계속되면 '
            'uv run python -m lawbot.check_deploy로 모델 서버를 확인하세요.'
        )
    # missing or malformed model folder on the model server, or a missing system file in the web app
    if kind == 'model_load':
        return (
            f'{spec.label} 모델을 불러오지 못했습니다: {spec.model} ({name}). '
            'uv run python -m lawbot_model_server.check와 uv run python -m lawbot.check_deploy로 확인하세요.'
        )
    stage_msg = STAGE_ERRORS.get(kind)
    return None if stage_msg is None else f'{stage_msg} ({name}). 다시 질문해 주세요.'


def page_title(app):
    """Page and tab title, with LAWBOT_INSTANCE appended when set (e.g. 'Lawbot · 개발' to tell production from development)."""
    cfg = getattr(app, 'settings', None)
    name = cfg.instance if cfg is not None and cfg.chat_concurrency is not None else instance_name()
    return f'{app.profile.title} · {name}' if name else app.profile.title


def intro_text(app):
    if getattr(app, 'decree', None) is None:
        return '질문과 관련된 조문 3개를 찾아 그 조문을 근거로 답합니다. '
    return (
        f'질문과 관련된 법률 조문 3개를 찾아 그 조문을 근거로 답합니다. {app.profile.model.label}는 관련 시행령·시행규칙을 '
        f'최대 {app.decree.k}개 더 붙입니다. '
    )


def sources_title(app):
    if getattr(app, 'decree', None) is not None:
        return f'검색된 조문 (법률 3개 + 시행령·시행규칙 최대 {app.decree.k}개)'
    return '검색된 조문 (상위 3개)'


CHAT_CONCURRENCY_LIMIT = 16


def chat_concurrency(env=None):
    """LAWBOT_CHAT_CONCURRENCY limits simultaneous web-app questions (default 1)."""
    env = os.environ if env is None else env
    raw = (env.get('LAWBOT_CHAT_CONCURRENCY') or '1').strip()
    if not raw.isdigit() or not 1 <= int(raw) <= CHAT_CONCURRENCY_LIMIT:
        raise ValueError(f'LAWBOT_CHAT_CONCURRENCY는 1–{CHAT_CONCURRENCY_LIMIT} 정수: {raw!r}')
    return int(raw)
