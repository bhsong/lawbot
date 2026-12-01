"""Resolve the launchd scheduler's action from the last-use marker."""

import argparse
import os
import stat
from contextlib import suppress
from pathlib import Path
from time import time

from lawbot import envfile
from lawbot_common.model_use import KEY as MODEL_USE_KEY

IDLE_SECONDS = 3600


def _use_operation(value: str, epoch: float | None) -> tuple[str, str]:
    try:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or not os.access(path, os.R_OK):
            return 'stop', 'unreadable'
    except FileNotFoundError:
        return 'stop', '-'
    except OSError, RuntimeError, ValueError:
        return 'stop', 'unreadable'
    age = (time() if epoch is None else epoch) - info.st_mtime
    if age < 0:
        return 'stop', 'future'
    return ('stop' if age > IDLE_SECONDS else 'start'), '-'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--epoch', type=float)
    args = parser.parse_args()

    try:
        marker = os.environ.get(MODEL_USE_KEY)
        if marker is None:
            with suppress(FileNotFoundError):
                marker = envfile.read_model_use_file(Path('.env'))
    except OSError, ValueError:
        print(f'Cannot read {MODEL_USE_KEY} from .env.')
        return 1
    if not marker:
        print(f'{MODEL_USE_KEY} is not configured.')
        return 1
    print(*_use_operation(marker, args.epoch))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
