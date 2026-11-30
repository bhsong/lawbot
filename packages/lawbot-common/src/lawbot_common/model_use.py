"""Signal use of the shared local model servers without controlling launchd."""

import os
import stat
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic

from lawbot_common.logs import logger

KEY = 'LAWBOT_MODEL_USE_FILE'
INTERVAL = 60
_lock = Lock()
_last: tuple[str, float] | None = None


def mark_use(value: str | None = None) -> None:
    """Refresh the marker at most once a minute per process. I/O failures only warn."""
    global _last
    if value is None:
        value = os.environ.get(KEY)
    if not value:
        return
    with _lock:
        now = monotonic()
        if _last is not None and _last[0] == value and now - _last[1] < INTERVAL:
            return
        try:
            path = Path(value).expanduser()
            if not path.is_absolute():
                raise ValueError
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                    raise ValueError
                os.utime(fd)
            finally:
                os.close(fd)
            _last = value, now
        except OSError, RuntimeError, ValueError:
            logger('lawbot', 'lawbot').warning(
                'Cannot update %s; check the absolute file path and its permissions.', KEY
            )


@contextmanager
def keep_models_in_use(value: str | None = None):
    """Refresh the marker throughout model work, including gaps between requests."""
    if value is None:
        value = os.environ.get(KEY)
    if not value:
        yield
        return
    mark_use(value)
    done = Event()

    def refresh():
        while not done.wait(INTERVAL):
            mark_use(value)

    heartbeat = Thread(target=refresh, name='model-use', daemon=True)
    heartbeat.start()
    try:
        yield
    finally:
        done.set()
        heartbeat.join()
