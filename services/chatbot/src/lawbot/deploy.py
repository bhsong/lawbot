"""Web app deployment profiles pair a retrieval corpus with one answer model."""

import os
from dataclasses import dataclass
from pathlib import Path

from lawbot import paths

# max tokens for encoding a law article (longest v4 article, 2,088 tokens, rounded up to a multiple of 256)
MAX_SEQ = 2304


@dataclass(frozen=True)
class ModelSpec:
    key: str  # Stable identifier in request logs and feedback records.
    label: str  # Display name in the web app.
    model: str  # Model ID sent in the chat completions request.


@dataclass(frozen=True)
class Profile:
    name: str  # 'v4' / 'v5' (stored in request logs and feedback records)
    title: str  # web app title
    articles: Path  # article CSV
    emb_model: str  # retrieval embedding model id (model server /v1/embeddings)
    max_seq: int  # max tokens for encoding an article
    system_file: Path  # System prompt for the selected corpus profile.
    model: ModelSpec


def _model(name, default, env):
    return (env.get(name) or '').strip() or default


def _positive_int(name, default, env):
    """Positive integer setting (``default`` when unset)."""
    raw = (env.get(name) or '').strip() or str(default)
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError(f'{name}는 1 이상의 정수: {raw!r}')
    return int(raw)


def _path(name, default, env):
    """Return the path from the environment variable if set (article CSV, system file).

    Relative paths are resolved against the repo root.
    """
    p = Path(env.get(name) or default).expanduser()
    return p if p.is_absolute() else paths.ROOT / p


def profile_name(env=None) -> str:
    env = os.environ if env is None else env
    name = (env.get('LAWBOT_PROFILE') or '').strip() or 'v4'
    if name not in ('v4', 'v5'):
        raise ValueError(f'LAWBOT_PROFILE은 v4 또는 v5여야 합니다: {name!r}')
    return name


def article_paths(name: str, env=None) -> tuple[Path, Path]:
    """Return the law-only and combined CSV paths for the selected profile."""
    env = os.environ if env is None else env
    data = paths.DATA / name
    prefix = f'LAWBOT_{name.upper()}'
    return (
        _path(f'{prefix}_ARTICLES', data / f'articles_{name}.csv', env),
        _path(f'{prefix}_DECREE_ARTICLES', data / f'law_articles_{name}_decree.csv', env),
    )


def get_profile(env=None) -> Profile:
    """Select the retrieval corpus and the Pro system prompt; default to v4."""
    env = os.environ if env is None else env
    name = profile_name(env)
    law, combined = article_paths(name, env)
    v5 = name == 'v5'
    pro_system = _path('LAWBOT_PRO_SYSTEM', paths.V5_SYSTEM_CONCISE if v5 else paths.V4_SYSTEM_CONCISE, env)
    pro = ModelSpec('pro', 'Lawbot Pro', _model('LAWBOT_PRO_MODEL', 'qwen3.8-27b-4bit', env))
    return Profile(
        name,
        'Lawbot',
        combined if decree_enabled(env) else law,
        _model('LAWBOT_EMB_MODEL', 'lawbot-emb-v6' if v5 else 'lawbot-emb-v4', env),
        _positive_int('LAWBOT_MAX_SEQ', 4352 if v5 else MAX_SEQ, env),
        pro_system,
        pro,
    )


@dataclass(frozen=True)
class RerankerConfig:
    model: str  # reranker model id (model server /v1/rerank, Qwen3-Reranker-4B)
    # embedding top candidates passed to the reranker (10 in the v4 experiment); the final article count is service.TOP_K
    candidates: int


def reranker(profile, env=None):
    """Return reranker settings when LAWBOT_RERANKER_ENABLED=1, otherwise None.

    Off by default: the embedding top 3 are used as is.
    """
    env = os.environ if env is None else env
    flag = env.get('LAWBOT_RERANKER_ENABLED', '0')
    if flag not in ('0', '1'):
        raise ValueError(f'LAWBOT_RERANKER_ENABLED는 0 또는 1: {flag!r}')
    if flag == '0':
        return None
    raw = env.get('LAWBOT_RERANKER_CANDIDATES') or '10'
    if not raw.strip().isdigit() or int(raw) < 1:
        raise ValueError(f'LAWBOT_RERANKER_CANDIDATES는 1 이상의 정수: {raw!r}')
    return RerankerConfig(_model('LAWBOT_RERANK_MODEL', 'qwen3-reranker-4b', env), int(raw))


# ---- Decree (enforcement decree and rule) attachment ----
# Law retrieval (embedding top 10 -> reranker -> 3) is unchanged; the 397 decree articles go separately through embedding top 10 -> the same reranker -> filter -> at most k attached
# Filter (same1+other0.9, chosen on val): decrees of the same law as the top law article pass; other laws pass only when the reranker score >= tau (lawbot.decree)
DECREE_CANDIDATES = 10  # decree embedding candidates (same as the experiment)
# max tokens for encoding a decree article (longest 3,017 tokens, same as the experiment); laws keep the profile max_seq
DECREE_MAX_SEQ = 3072
# other article CSVs use LAWBOT_MAX_SEQ and LAWBOT_DECREE_MAX_SEQ (lawbot-max-seq computes them with the same rule; v5: 4,352 and 5,120)
DECREE_TAU, DECREE_K = 0.9, 2


@dataclass(frozen=True)
class DecreeConfig:
    tau: float  # reranker score a decree of another law needs to pass
    k: int  # maximum number of attached decrees
    candidates: int = DECREE_CANDIDATES
    max_seq: int = DECREE_MAX_SEQ


def decree_max_seq(env=None):
    """Max tokens for encoding decree articles (LAWBOT_DECREE_MAX_SEQ, else DECREE_MAX_SEQ).

    Shared by the web app and the cache (lawbot-reindex).
    """
    env = os.environ if env is None else env
    default = 5120 if profile_name(env) == 'v5' else DECREE_MAX_SEQ
    return _positive_int('LAWBOT_DECREE_MAX_SEQ', default, env)


def decree_enabled(env=None):
    env = os.environ if env is None else env
    flag = env.get('LAWBOT_DECREE_ENABLED', '0')
    if flag not in ('0', '1'):
        raise ValueError(f'LAWBOT_DECREE_ENABLED는 0 또는 1: {flag!r}')
    return flag == '1'


def decree(profile, env=None):
    """Return decree attachment settings when LAWBOT_DECREE_ENABLED=1, otherwise None.

    Off by default (three law articles only). Rejected when the reranker is off, because filtering uses reranker scores.
    """
    env = os.environ if env is None else env
    if not decree_enabled(env):
        return None
    if reranker(profile, env) is None:
        raise ValueError(
            '시행령·시행규칙 첨부는 리랭커 점수로 거르므로 리랭커가 필요합니다. '
            'LAWBOT_RERANKER_ENABLED=1로 켜거나 LAWBOT_DECREE_ENABLED=0으로 끄세요.'
        )
    raw = env.get('LAWBOT_DECREE_TAU') or str(DECREE_TAU)
    try:
        tau = float(raw)
    except ValueError:
        raise ValueError(f'LAWBOT_DECREE_TAU는 0~1 숫자: {raw!r}') from None
    if not 0.0 <= tau <= 1.0:
        raise ValueError(f'LAWBOT_DECREE_TAU는 0~1 숫자: {raw!r}')
    raw = env.get('LAWBOT_DECREE_K') or str(DECREE_K)
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError(f'LAWBOT_DECREE_K는 1 이상의 정수: {raw!r}')
    return DecreeConfig(tau, int(raw), max_seq=decree_max_seq(env))
