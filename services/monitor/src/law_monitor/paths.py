"""Runtime data locations of the law change collector."""

import os
from dataclasses import dataclass
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parents[2]  # services/monitor/src/law_monitor/paths.py → services/monitor


def default_home() -> Path:
    """Where runtime data (data/, logs/) lives: LAW_MONITOR_HOME, else services/monitor."""
    env = os.environ.get('LAW_MONITOR_HOME')
    return Path(env).expanduser() if env else SERVICE_DIR


@dataclass(frozen=True)
class Paths:
    """Runtime data locations under the monitor home."""

    home: Path

    @property
    def data(self) -> Path:
        return self.home / 'data'

    @property
    def repos(self) -> Path:  # legalize-kr and admrule-kr partial clones (bare)
        return self.data / 'repos'

    @property
    def files(self) -> Path:  # copies of file content (by blob hash, identical content once)
        return self.data / 'files'

    @property
    def events(self) -> Path:  # change event JSON (input of the summary stage)
        return self.data / 'events'

    @property
    def replay(self) -> Path:  # replay results (independent of the events table and cursors)
        return self.data / 'replay'

    @property
    def state_db(self) -> Path:
        return self.data / 'state.db'

    @property
    def lock(self) -> Path:  # run lock (lock.run_lock)
        return self.data / '.lock'

    @property
    def logs(self) -> Path:
        return self.home / 'logs'

    def rel(self, path: Path) -> str:
        """Path written in event JSON: relative to HOME."""
        return path.relative_to(self.home).as_posix()
