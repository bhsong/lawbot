""".env parser shared by the web app, the model server and the monitor.

Format: one KEY=VALUE per line, ``#`` comments, an optional ``export`` prefix and quoted values (kept verbatim).
A trailing `` # comment`` after an unquoted value is dropped. Services differ only in which variables they
allow. Malformed or disallowed lines are reported by line number only; values are never printed.
"""

import os
import re
import stat
from pathlib import Path

LINE = re.compile(r'(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)')


def lawbot_keys(key):
    """Top-level .env of the repo (web app and model server): LAWBOT_* only.

    Other server settings such as addresses are fixed in code and cannot be changed from the file.
    """
    return key.startswith('LAWBOT_') and key != 'LAWBOT_ENV_FILE'


def parse(text, name='.env', allowed=lawbot_keys):
    """Return ``{name: value}``.

    Raises ValueError with the line number for malformed lines or keys rejected by ``allowed``.
    """
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        m = LINE.fullmatch(line)
        if not m:
            raise ValueError(f'{name} {n}번째 줄 형식이 KEY=VALUE가 아닙니다')
        key, value = m[1], m[2].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '\'"':
            value = value[1:-1]  # quoted values are kept verbatim (may contain #)
        else:
            value = re.sub(r'\s+#.*$', '', value)  # ' # comment' after an unquoted value
        if not allowed(key):
            raise ValueError(f'{name} {n}번째 줄: 이 파일에서 설정할 수 없는 변수 {key}')
        out[key] = value
    return out


def read(path, allowed):
    """Return None when the file is missing, otherwise the result of ``parse``."""
    path = Path(path)
    if not path.is_file():
        return None
    return parse(path.read_text(encoding='utf-8'), path.name, allowed)


def source_path(default, root) -> Path | None:
    """Resolve the configured source even if it does not exist yet."""
    env = os.environ.get('LAWBOT_ENV_FILE')
    if env == '':
        return None
    path = Path(env).expanduser() if env else Path(default)
    return path if path.is_absolute() else Path(root) / path


def load(default, root, secrets, log, *, allowed=lawbot_keys):
    """Load the repo's top-level .env into os.environ, keeping variables already set in the shell.

    The web app and model server call this first in ``main``. Returns the path read, or None.
    The file is the one named by LAWBOT_ENV_FILE (relative to ``root``), else ``default``;
    LAWBOT_ENV_FILE='' disables loading. ``secrets`` lists variables that trigger a warning when set
    in a file other users can read. ``log`` is the service logger (lawbot_common.logs).
    """
    path = source_path(default, root)
    if path is None:
        return None
    if not path.is_file():
        if os.environ.get('LAWBOT_ENV_FILE'):  # An explicitly configured file must exist.
            raise FileNotFoundError(f'LAWBOT_ENV_FILE 파일 없음: {path}')
        return None
    values = read(path, allowed) or {}
    found = [k for k in secrets if values.get(k)]
    if found and path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):  # report the variable name only, never the value
        log.warning(
            f'경고: {path.name}에 비밀 값({", ".join(found)})이 있는데 다른 사용자도 읽을 수 있습니다. chmod 600 {path}'
        )
    for k, v in values.items():
        os.environ.setdefault(k, v)
    log.info(f'설정 파일 {path} ({len(values)}개, 셸에 있는 변수 우선)')
    return path
