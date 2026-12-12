"""Collector interface.

Collectors read state, compare and return a CollectResult without storing anything. The runner stores the
results of all collectors in one transaction, so a failure midway leaves state unchanged and the changes are
picked up again on the next run.
File failures preserve healthy results without advancing cursors or replacing baselines.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from law_monitor.config import Config
from law_monitor.paths import Paths
from law_monitor.state import ItemState, State


@dataclass
class RunContext:
    config: Config
    state: State
    paths: Paths
    mode: str  # 'bootstrap' | 'normal' | 'replay'
    run_id: str
    now: Callable[[], datetime]


@dataclass
class CollectResult:
    events: list[dict] = field(default_factory=list)
    diffs: dict[str, str] = field(default_factory=dict)  # event_id -> raw unified diff
    cursors: dict[str, str] = field(default_factory=dict)
    items: list[ItemState] = field(default_factory=list)
    removed: list[tuple[str, str]] = field(default_factory=list)  # (source, item_id)
    # bootstrap: delete this source's existing items and start over
    replace_sources: list[str] = field(default_factory=list)
    baselines: dict[str, str] = field(default_factory=dict)
    baselines_added: int = 0
    file_failures: dict[str, str] = field(default_factory=dict)


class Collector(Protocol):
    name: str

    def has_baseline(self, state: State) -> bool: ...

    def collect(self, ctx: RunContext) -> CollectResult: ...
