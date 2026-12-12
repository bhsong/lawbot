"""Load the repo's top-level .env into the environment (called first by server.main and check).

The rules are those of lawbot_common.envfile (shared with the web app and monitor): LAWBOT_* only, shell
variables win, and LAWBOT_ENV_FILE selects the file.
"""

from pathlib import Path

from lawbot_common import envfile as common
from lawbot_common.logs import logger

ROOT = Path(__file__).resolve().parents[4]  # services/model-server/src/lawbot_model_server/envfile.py -> repo root
DEFAULT = ROOT / '.env'
SECRETS = ('LAWBOT_PW', 'LAWBOT_MODEL_TOKEN')  # warn when file permissions are too broad


def parse(text, name='.env'):
    return common.parse(text, name, common.lawbot_keys)


def load():
    return common.load(DEFAULT, ROOT, SECRETS, logger('lawbot_model_server', 'model-server'))
