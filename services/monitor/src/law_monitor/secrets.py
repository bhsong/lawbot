"""Read credentials from the environment, monitor configuration, then shared generation configuration."""

import os

from law_monitor.paths import SERVICE_DIR
from lawbot_common import envfile
from lawbot_common.model_use import KEY as MODEL_USE_KEY

ENV_FILE = SERVICE_DIR / '.env'
ROOT_ENV_FILE = SERVICE_DIR.parents[1] / '.env'
ROOT_KEYS = ('LAWBOT_LLM_BASE_URL', 'LAWBOT_LLM_API_KEY')
# Removed setting, still accepted (and ignored) so an older services/monitor/.env keeps loading.
RETIRED_KEYS = ('LAWBOT_LLM_ALLOW_EXTERNAL',)
MODEL_USE_KEYS = (MODEL_USE_KEY, 'LAWBOT_MODEL_SERVER_WAIT')


def monitor_keys(key):
    """Accept monitor settings and the shared generation endpoint credentials."""
    return key.startswith(('LAW_', 'DATA_GO_KR_')) or key in ROOT_KEYS + MODEL_USE_KEYS + RETIRED_KEYS


def get(key: str, *, root: bool = False, keep_empty: bool = False) -> str | None:
    """Read a setting with environment precedence; only generation keys can use the root file."""
    value = os.environ.get(key)
    if value is None or (not keep_empty and not value):
        value = (envfile.read(ENV_FILE, monitor_keys) or {}).get(key)
    if (value is None or (not keep_empty and not value)) and root and key in ROOT_KEYS + MODEL_USE_KEYS:
        value = (envfile.read(ROOT_ENV_FILE, envfile.lawbot_keys) or {}).get(key)
    return value if keep_empty else value or None


def law_oc() -> str | None:
    """Ministry of Government Legislation Open API key (OC)."""
    return get('LAW_OC')
