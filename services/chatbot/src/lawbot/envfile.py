"""Load the repo's top-level .env into the environment (called first by main of app, check_deploy, eval_v4, ...).

The rules are those of lawbot_common.envfile (shared with the model server and monitor): LAWBOT_* only, shell
variables win, and LAWBOT_ENV_FILE selects the file.
"""

import re
from pathlib import Path

from lawbot.paths import ROOT
from lawbot_common import envfile as common
from lawbot_common.logs import logger
from lawbot_common.model_use import KEY as MODEL_USE_KEY

DEFAULT = ROOT / '.env'
SECRETS = ('LAWBOT_PW', 'LAWBOT_MODEL_TOKEN', 'LAWBOT_ADMIN_PW_HASH', 'LAWBOT_CALENDAR_ADMIN_TOKEN')
MODEL_USE_LINE = re.compile(rf'^\s*(?:export\s+)?{MODEL_USE_KEY}(?![A-Za-z0-9_])')


def parse(text, name='.env'):
    return common.parse(text, name, common.lawbot_keys)


def read_model_use_file(path: Path) -> str | None:
    """Read only the scheduler's marker path, ignoring unrelated assignments."""
    with path.open(encoding='utf-8') as file:
        lines = ''.join(line for line in file if MODEL_USE_LINE.match(line))
    return parse(lines, path.name).get(MODEL_USE_KEY)


def load():
    return common.load(DEFAULT, ROOT, SECRETS, logger('lawbot', 'lawbot'))
