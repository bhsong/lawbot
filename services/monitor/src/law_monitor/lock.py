"""Run lock: flock on data/.lock so law-monitor runs sharing a home (state.db, repository clones) never run at the same time.

If launchd's daily overlaps a manual collect or summarize, both processes fetch the same bare repository and
write the same state.db. The OS releases a flock when the process dies, so stale lock files need no cleanup.
"""

import fcntl
from contextlib import contextmanager

from law_monitor.paths import Paths


class AlreadyRunning(RuntimeError):
    pass


@contextmanager
def run_lock(paths: Paths):
    paths.data.mkdir(parents=True, exist_ok=True)
    f = open(paths.lock, 'a')
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        raise AlreadyRunning(f'다른 law-monitor 실행 중입니다 ({paths.lock}). 끝난 뒤 다시 실행하세요') from None
    try:
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()
