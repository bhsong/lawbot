"""Signal use of the shared local model servers without controlling launchd."""

import os
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic

from lawbot_common.logs import logger

KEY = 'LAWBOT_MODEL_USE_FILE'
INTERVAL = 60
_lock = Lock()
_last: tuple[str, float] | None = None


def mark_use() -> None:
    """Touch the configured marker at most once a minute per process. I/O failures only warn."""
    global _last
    if not (value := os.environ.get(KEY)):
        return
    with _lock:
        now = monotonic()
        if _last is not None and _last[0] == value and now - _last[1] < INTERVAL:
            return
        _last = value, now
        try:
            path = Path(value).expanduser()
            if not path.is_absolute() or path.is_dir():
                raise ValueError
            path.touch(mode=0o600)
        except OSError, RuntimeError, ValueError:
            logger('lawbot', 'lawbot').warning(
                'Cannot update %s; check the absolute file path and its permissions.', KEY
            )


@contextmanager
def keep_models_in_use():
    """Mark an evaluation for its entire lifetime, including gaps between model requests."""
    if not os.environ.get(KEY):
        yield
        return
    mark_use()
    done = Event()

    def refresh():
        while not done.wait(INTERVAL):
            mark_use()

    heartbeat = Thread(target=refresh, name='model-use', daemon=True)
    heartbeat.start()
    try:
        yield
    finally:
        done.set()
        heartbeat.join()
