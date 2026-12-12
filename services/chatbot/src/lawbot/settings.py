"""Web app runtime settings: read once at startup, validate everything, and report all invalid values together.

The rules for each value (default, range, error message) stay in the functions of their original modules
(security, deploy, service, app, feedback); this module passes the same environment mapping (env) to them and
collects the results. The run paths (app.main, load_app, evaluation commands) use this object.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

from lawbot.auth import AdminCredentials, admin_credentials
from lawbot.deploy import DecreeConfig, Profile, RerankerConfig
from lawbot.feedback import Feedback
from lawbot_common.llm_endpoint import endpoint


class SettingsError(ValueError, RuntimeError):
    """Collected settings errors. Values (passwords, tokens) are never included.

    Subclasses both ValueError and RuntimeError to match existing ``except`` clauses.
    """


@dataclass(frozen=True)
class Settings:
    """Web app settings read from the environment (.env); the fields after ``embed_cache`` are read only for the web UI."""

    profile: Profile
    reranker: RerankerConfig | None
    decree: DecreeConfig | None
    model_server: str  # http://127.0.0.1:<port>
    model_token: str
    llm_url: str  # Dedicated generation API base URL.
    llm_key: str
    llm_external: bool
    server_wait: float  # wait for the model server at startup (seconds)
    read_timeout: float  # max wait between response chunks while answering (seconds)
    request_log: Path | None  # request log file (None disables logging)
    embed_cache: Path | None  # article embedding cache folder (None re-embeds every time, LAWBOT_EMBED_CACHE=0)
    # web UI only (read only with web=True; None for evaluation and check commands)
    auth: tuple | None = None  # (user, password)
    port: int | None = None
    instance: str | None = None
    chat_concurrency: int | None = None
    feedback: Feedback | None = None
    db: Path | None = None
    admin: AdminCredentials | None = None
    calendar_api_url: str | None = None
    calendar_admin_token: str | None = field(default=None, repr=False)
    corpus: str = 'csv'
    consult_trace: bool = False


MISSING_SERVER = (
    '모델 서버 주소가 없습니다: .env에 LAWBOT_MODEL_SERVER=http://127.0.0.1:<모델 서버 포트>와 '
    'LAWBOT_MODEL_TOKEN을 적고, uv run lawbot-model-server로 모델 서버를 띄우세요.'
)


def embed_cache_dir(env):
    """LAWBOT_EMBED_CACHE: the cache folder for '1' (default), None for '0'."""
    from lawbot.embed_cache import CACHE_DIR

    value = (env.get('LAWBOT_EMBED_CACHE') or '1').strip()
    if value not in ('0', '1'):
        raise ValueError(f'LAWBOT_EMBED_CACHE는 0 또는 1: {value!r}')
    return CACHE_DIR if value == '1' else None


def corpus_mode(env):
    """Read the corpus source and require a configured DB for DB mode."""
    mode = env.get('LAWBOT_CORPUS', 'csv').strip()
    if mode not in ('csv', 'db'):
        raise ValueError('LAWBOT_CORPUS는 csv 또는 db여야 합니다.')
    if mode == 'db' and not (env.get('LAWBOT_DB') or '').strip():
        raise ValueError('LAWBOT_CORPUS=db에는 LAWBOT_DB가 필요합니다.')
    return mode


def consult_trace_enabled(env):
    """Enable consultation storage only when a DB is configured."""
    value = env.get('LAWBOT_CONSULT_TRACE', '').strip() or '1'
    if value not in ('0', '1'):
        raise ValueError('LAWBOT_CONSULT_TRACE는 0 또는 1이어야 합니다.')
    return value == '1' and bool((env.get('LAWBOT_DB') or '').strip())


def load(env=None, web=False):
    """Read settings from ``env`` (os.environ by default). With ``web=True`` also login, port, concurrency and feedback (web app startup).

    Any invalid value is collected into one SettingsError before connecting to the model server.
    """
    from lawbot import deploy, feedback, security, service

    env = dict(os.environ if env is None else env)
    errors, got = [], {}

    def take(key, fn):
        try:
            got[key] = fn()
        except (ValueError, RuntimeError) as e:
            errors.append(str(e))
            got[key] = None
        return got[key]

    profile = take('profile', lambda: deploy.get_profile(env))
    if profile is not None:
        rr = take('reranker', lambda: deploy.reranker(profile, env))
        if rr is not None and rr.candidates < service.TOP_K:
            errors.append(f'LAWBOT_RERANKER_CANDIDATES는 {service.TOP_K} 이상: {rr.candidates}')
        take('decree', lambda: deploy.decree(profile, env))
    url = take('model_server', lambda: security.model_server_url(env))
    if url is None and not any('LAWBOT_MODEL_SERVER' in e for e in errors):
        errors.append(MISSING_SERVER)
    take('model_token', lambda: security.model_token(min_len=16, env=env))
    llm = take('llm', lambda: endpoint(env))
    got['llm_url'], got['llm_key'], got['llm_external'] = llm or (None, None, None)
    take('server_wait', lambda: service.server_wait(env))
    take('read_timeout', lambda: service.read_timeout(env))
    take('request_log', lambda: service.request_log_path(env))
    take('embed_cache', lambda: embed_cache_dir(env))
    corpus = take('corpus', lambda: corpus_mode(env))
    if db := (env.get('LAWBOT_DB') or '').strip():
        from lawbot.db.connection import db_path
        from lawbot.db.migrate import startup_path

        take('db', lambda: startup_path(db) if web or corpus == 'db' else db_path(db))
    if web:
        from lawbot import view

        take('consult_trace', lambda: consult_trace_enabled(env))
        take('auth', lambda: security.auth(env))
        take('admin', lambda: admin_credentials(env, db_configured=bool(db)))
        take('calendar_api_url', lambda: security.calendar_api_url(env))
        take('calendar_admin_token', lambda: security.calendar_admin_token(env))
        take('port', lambda: security.server_port(env))
        take('instance', lambda: security.instance_name(env))
        take('chat_concurrency', lambda: view.chat_concurrency(env))
        take('feedback', lambda: feedback.from_env(env, db=got.get('db')))
    if errors:
        raise SettingsError(f'설정 오류 {len(errors)}개:\n' + '\n'.join(f'- {e}' for e in errors))
    fields = Settings.__dataclass_fields__
    return Settings(**{k: v for k, v in got.items() if k in fields})
