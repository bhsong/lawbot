"""Runner: runs the collectors in turn and stores results as event files plus one transaction.

- An exception in one collector is caught, recorded in runs.summary_json, and the next collector runs.
- After 3 consecutive failures a collector_failing event is recorded once (for "collection stopped" alerts).
- Events have content-based event_ids, so repeated runs on the same day store each event once.
File failures are persisted alongside healthy events and items as a partial run.
"""

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from law_monitor import checks as checks_mod
from law_monitor.collectors.base import Collector, CollectResult, RunContext
from law_monitor.collectors.legalize_git import LawMatcher, LegalizeGitCollector, default_collectors
from law_monitor.config import Config
from law_monitor.enrich import LawGoEnricher
from law_monitor.events import EventStore, make_event_id
from law_monitor.gitrepo import GitError, GitRepo
from law_monitor.lawgo import LawGoClient
from law_monitor.llm import ChatClient
from law_monitor.paths import Paths
from law_monitor.state import State
from law_monitor.summarize import SummaryCapture, SummaryResult, load_events, write_summary
from lawbot_common.erp_daily import replace_file

KST = timezone(timedelta(hours=9), 'KST')
FAILING_AFTER = 3
log = logging.getLogger('law_monitor')


def _baseline_suffix(count: int) -> str:
    return f' · 기준점 추가 {count}개' if count else ''


class BootstrapRequired(RuntimeError):
    pass


class AlreadyBootstrapped(RuntimeError):
    pass


class MissingSecret(RuntimeError):
    pass


@dataclass
class RunSummary:
    run_id: str
    mode: str
    ok: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    line: str = ''


class Monitor:
    """Law change collector: runs the collectors, stores events and runs the summary and checks."""

    def __init__(
        self,
        paths: Paths,
        config: Config,
        *,
        collectors: list[Collector] | None = None,
        now: Callable[[], datetime] | None = None,
        lawgo: LawGoClient | None = None,
        llm: ChatClient | None = None,
    ):
        """Without ``lawgo`` only bootstrap works (collect and replay need source enrichment from the Ministry of Government Legislation, so they refuse). ``llm`` is the summary model."""
        self.paths, self.config, self.lawgo, self.llm = paths, config, lawgo, llm
        enricher = LawGoEnricher(lawgo, config) if lawgo is not None else None
        self.collectors: list[Collector] = list(
            collectors if collectors is not None else default_collectors(config, enricher)
        )
        self.now = now or (lambda: datetime.now(KST))
        self.state = State(paths.state_db)

    def _select(self, only: str | None) -> list[Collector]:
        if only is None:
            return list(self.collectors)
        chosen = [c for c in self.collectors if c.name == only]
        if not chosen:
            raise ValueError(f'없는 수집기: {only} (있는 것: {", ".join(c.name for c in self.collectors)})')
        return chosen

    def _require_lawgo(self, chosen: list[Collector]) -> None:
        need = [c.name for c in chosen if getattr(c, 'needs_lawgo', False)]
        if need and self.lawgo is None:
            raise MissingSecret(
                f'법제처 인증키 LAW_OC가 없습니다 ({", ".join(need)}). 환경변수나 services/monitor/.env에 넣으세요'
            )

    def bootstrap(self, only: str | None = None, force: bool = False) -> RunSummary:
        """Only store the current state as the baseline (no events)."""
        chosen = self._select(only)
        done = [c.name for c in chosen if c.has_baseline(self.state)]
        if done and not force:
            raise AlreadyBootstrapped(f'이미 기준점이 있습니다: {", ".join(done)}. 다시 잡으려면 --force')
        return self._run(chosen, 'bootstrap')

    def collect(self, only: str | None = None) -> RunSummary:
        chosen = self._select(only)
        self._require_lawgo(chosen)
        missing = [c.name for c in chosen if not c.has_baseline(self.state)]
        if missing:
            raise BootstrapRequired(f'기준점이 없습니다: {", ".join(missing)}. 먼저 law-monitor bootstrap을 실행하세요')
        return self._run(chosen, 'normal')

    def replay(self, repo_key: str, since: str, until: str) -> list[dict]:
        """Write events for the since..until window to data/replay/<since>_<until>/ without changing state."""
        collector = next(
            (c for c in self.collectors if isinstance(c, LegalizeGitCollector) and c.repo_key == repo_key), None
        )
        if collector is None:
            raise ValueError(f'replay할 수 있는 저장소가 아닙니다: {repo_key}')
        self._require_lawgo([collector])
        ctx = RunContext(self.config, self.state, self.paths, 'replay', 'replay', self.now)
        with _file_log(self.paths, self.now()):
            result, since_sha, until_sha = collector.replay(ctx, since, until)
            store = EventStore(self.paths.home, self.paths.replay / f'{since_sha[:8]}_{until_sha[:8]}', dated=False)
            for ev in result.events:
                store.write(ev, result.diffs.get(ev['event_id']))
            log.info(
                'replay %s %s..%s events=%d → %s',
                repo_key,
                since_sha[:8],
                until_sha[:8],
                len(result.events),
                self.paths.rel(store.base),
            )
            if result.file_failures:
                errors = '; '.join(f'{path}: {error}' for path, error in result.file_failures.items())
                raise ValueError(errors)
        return result.events

    def check(self, *, articles_enabled: bool = True) -> list:
        """Run the configured check commands in turn (law_monitor.checks) without changing state."""
        checks = self.config.checks
        if not articles_enabled:
            checks = tuple(check for check in checks if not check.uses_article_repo)
        with _file_log(self.paths, self.now()):
            return checks_mod.run(checks, self.paths)

    def summarize(
        self,
        *,
        events_dir=None,
        run_line: str | None = None,
        checks: list | None = None,
        managed_summary: tuple[Path, str] | None = None,
        use_model: bool = True,
    ) -> SummaryResult:
        """Write a report and process pending events, optionally without model text.

        With events_dir, write summary.md there and leave the state unchanged.
        """
        client = self.llm if use_model else None
        if use_model and client is None:
            raise MissingSecret(
                '요약 모델 설정이 없습니다: LAWBOT_LLM_BASE_URL·LAWBOT_LLM_API_KEY '
                '(환경변수, services/monitor/.env 또는 레포 최상위 .env)'
            )
        now = self.now()
        run_id = None
        capture = SummaryCapture({}) if managed_summary and use_model else None
        with _file_log(self.paths, now):
            if events_dir is not None:
                folder = self.paths.home / events_dir if not events_dir.is_absolute() else events_dir
                items: list[tuple[str, str | None]] = [
                    (p.stem, self.paths.rel(p) if p.is_relative_to(self.paths.home) else str(p))
                    for p in sorted(folder.glob('*.json'))
                ]
                events, paths, unavailable = load_events(self.paths.home, items)
                out = folder / 'summary.md'
                window = f'replay 구간 `{folder.name}`'
            else:
                # detection window: from the last summary run (or the first collection = bootstrap) until now, by when changes entered the repository
                since = self.state.last_summary_started() or self.state.first_run_started()
                window = (
                    f'{_hm(since) if since else "처음"} ~ {_hm(now.isoformat())} 사이 새로 감지된 변경 '
                    '(저장소 반영 기준, 공포일과 다를 수 있음)'
                )
                run_id = f'{now.strftime("%Y%m%dT%H%M%S")}-{uuid.uuid4().hex[:6]}'
                self.state.start_run(run_id, 'summarize', now.isoformat(timespec='seconds'))
                events, paths, unavailable = load_events(self.paths.home, self.state.pending_events(), capture)
                day = now.strftime('%Y-%m-%d')
                out = self.paths.data / 'summaries' / f'{day}.md'
                if out.exists():  # a second run on the same day does not overwrite the earlier file
                    out = out.with_name(f'{day}-{now.strftime("%H%M%S")}.md')
                if out.exists():
                    out = out.with_name(f'{day}-{run_id}.md')
            result, done = write_summary(
                events,
                paths,
                home=self.paths.home,
                client=client,
                out_path=out,
                title_date=now.strftime('%Y-%m-%d'),
                run_line=run_line,
                ran_at=now.isoformat(timespec='seconds'),
                window=window,
                checks=checks,
                unavailable=unavailable,
                overwrite=run_id is None,
                capture=capture,
            )
            if managed_summary is not None:
                target, managed_run = managed_summary
                payload = {'runId': managed_run, 'entries': capture.entries if capture else []}
                try:
                    replace_file(target, payload)
                except OSError, ValueError:
                    log.warning('Unable to export the managed morning summary')
                    if not use_model:
                        failure = '관리형 아침 요약 JSON을 교체하지 못했습니다'
                        result.failed = f'{result.failed} · {failure}' if result.failed else failure
                        result.pending = result.events
                        done.clear()
            if run_id is not None:
                finished = self.now().isoformat(timespec='seconds')
                if done:
                    self.state.mark_processed(done, finished)
                info = {
                    'summarize': {
                        'events': result.events,
                        'calls': result.calls,
                        'pending': result.pending,
                        'failed': result.failed,
                        'path': self.paths.rel(result.path),
                    }
                }
                self.state.finish_run(
                    run_id, finished, 'failed' if result.failed else 'ok', json.dumps(info, ensure_ascii=False)
                )
            log.info(
                'summarize events=%d calls=%d pending=%d → %s',
                result.events,
                result.calls,
                result.pending,
                result.path.name,
            )
        return result

    def refresh_article_repo(self) -> None:
        """Refresh the shared input without changing the law-event cursor or filter."""
        repo = GitRepo(self.paths.repos / 'legalize-kr')
        repo.ensure(self.config.repos['legalize-kr'])

    def collect_managed(
        self,
        run_id: str,
        selected: list[str],
        law_paths: list[str] | None,
        *,
        disabled_law_paths: list[str] | None = None,
    ) -> RunSummary:
        """Run the selected collectors for a managed daily run, resuming a run that was interrupted."""
        available = {collector.name: collector for collector in self.collectors}
        chosen = [collector for collector in self.collectors if collector.name in selected]
        skipped = {name: 'unavailable' for name in selected if name not in available}
        prior = self.state.conn.execute(
            "SELECT status,summary_json FROM runs WHERE run_id=? AND mode='normal'", (run_id,)
        ).fetchone()
        if prior and prior['status'] != 'running':
            details = json.loads(prior['summary_json'])
            failed = {
                name: item.get('error', 'unavailable')
                for name, item in details['collectors'].items()
                if item['status'] != 'ok'
            }
            line = f'collectors resumed={run_id}' + _baseline_suffix(details.get('baselines_added', 0))
            return RunSummary(run_id, 'normal', failed=failed, line=line)
        for collector in chosen:
            if collector.name == 'legalize_law' and isinstance(collector, LegalizeGitCollector):
                assert isinstance(collector.matcher, LawMatcher)
                collector.matcher.selected_paths = None if law_paths is None else frozenset(law_paths)
                collector.matcher.disabled_paths = frozenset(disabled_law_paths or ())
        ready = []
        for collector in chosen:
            try:
                self._require_lawgo([collector])
                if not collector.has_baseline(self.state):
                    raise BootstrapRequired('수집 기준점이 없습니다')
            except (MissingSecret, BootstrapRequired) as exc:
                skipped[collector.name] = str(exc)
            else:
                ready.append(collector)
        if 'legalize_law' in selected and not any(c.name == 'legalize_law' for c in ready):
            try:
                self.refresh_article_repo()
            except GitError, OSError:
                log.error('조문 입력 저장소 갱신 실패')
        return self._run(ready, 'normal', managed_id=run_id, skipped=skipped, resumed=prior is not None)

    def _run(
        self,
        chosen: list[Collector],
        mode: str,
        *,
        managed_id: str | None = None,
        skipped: dict[str, str] | None = None,
        resumed: bool = False,
    ) -> RunSummary:
        started = self.now()
        run_id = managed_id or f'{started.strftime("%Y%m%dT%H%M%S")}-{uuid.uuid4().hex[:6]}'
        summary = RunSummary(run_id, mode, failed=dict(skipped or {}))
        with _file_log(self.paths, started):
            if not resumed:
                self.state.start_run(run_id, mode, started.isoformat(timespec='seconds'))
            ctx = RunContext(self.config, self.state, self.paths, mode, run_id, self.now)
            results: dict[str, CollectResult] = {}
            per: dict[str, dict] = {
                name: {'status': 'failed', 'error': error} for name, error in summary.failed.items()
            }
            for c in chosen:
                try:
                    results[c.name] = c.collect(ctx)
                    result = results[c.name]
                    if result.file_failures:
                        error = '; '.join(f'{path}: {error}' for path, error in result.file_failures.items())
                        summary.failed[c.name] = error
                        per[c.name] = {
                            'status': 'failed',
                            'error': error,
                            'events': len(result.events),
                            'file_failures': result.file_failures,
                        }
                    else:
                        summary.ok.append(c.name)
                        per[c.name] = {'status': 'ok', 'events': len(result.events)}
                except Exception as e:
                    log.exception('%s 실패', c.name)
                    summary.failed[c.name] = f'{type(e).__name__}: {e}'
                    per[c.name] = {'status': 'failed', 'error': summary.failed[c.name]}

            events, diffs = {}, {}
            if mode != 'bootstrap':
                for r in results.values():
                    for ev in r.events:
                        if ev['event_id'] not in events and not self.state.event_exists(ev['event_id']):
                            events[ev['event_id']] = ev
                            if ev['event_id'] in r.diffs:
                                diffs[ev['event_id']] = r.diffs[ev['event_id']]
            for name, error in summary.failed.items():
                n = self.state.consecutive_failures(name) + 1
                per[name]['consecutive_failures'] = n
                if n == FAILING_AFTER:
                    ev = self._failing_event(name, error, n, run_id)
                    events[ev['event_id']] = ev

            store = EventStore(self.paths.home, self.paths.events)
            paths = {eid: self.paths.rel(store.write(ev, diffs.get(eid))) for eid, ev in events.items()}
            summary.events = list(events.values())
            failed = f'({",".join(summary.failed)})' if summary.failed else ''
            summary.line = (
                f'collectors={len(per)} ok={len(summary.ok)} failed={len(summary.failed)}{failed} '
                f'events={len(summary.events)}'
            )
            baselines_added = sum(result.baselines_added for result in results.values())
            details = {'collectors': per, 'events': len(events)}
            if managed_id:
                details['managed'] = True
            if baselines_added:
                details['baselines_added'] = baselines_added
            summary.line += _baseline_suffix(baselines_added)
            partial = summary.ok or any(r.events or r.items or r.removed for r in results.values())
            status = 'ok' if not summary.failed else ('partial' if partial else 'failed')
            finished = self.now().isoformat(timespec='seconds')
            self.state.apply(
                cursors={k: v for r in results.values() for k, v in r.cursors.items()},
                items=[it for r in results.values() for it in r.items],
                removed=[x for r in results.values() for x in r.removed],
                events=summary.events,
                event_paths=paths,
                replace_sources=[s for r in results.values() for s in r.replace_sources],
                baselines={k: v for r in results.values() for k, v in r.baselines.items()},
                now=finished,
                run=(
                    run_id,
                    finished,
                    status,
                    json.dumps(details, ensure_ascii=False),
                ),
            )
            log.info('%s %s', mode, summary.line)
        return summary

    def _failing_event(self, name: str, error: str, n: int, run_id: str) -> dict:
        return {
            'event_id': make_event_id(name, 'collector_failing', run_id),
            'detected_at': self.now().isoformat(timespec='seconds'),
            'category': None,
            'source': name,
            'change_type': 'collector_failing',
            'target': {'item_id': name},
            'dates': {},
            'old': None,
            'new': None,
            'diff': {'kind': 'none', 'path': None, 'chunks': []},
            'context': {'error': error, 'consecutive_failures': n, 'run_id': run_id},
        }


def _hm(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime('%Y-%m-%d %H:%M')


class _file_log:
    """Append this run's log to logs/collector-YYYYMMDD.log (the last line is the run summary)."""

    def __init__(self, paths: Paths, when: datetime):
        self.path = paths.logs / f'collector-{when.strftime("%Y%m%d")}.log'

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handler = logging.FileHandler(self.path, encoding='utf-8')
        self.handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s'))
        log.addHandler(self.handler)
        if log.level == logging.NOTSET or log.level > logging.INFO:
            log.setLevel(logging.INFO)
        return self

    def __exit__(self, *exc):
        log.removeHandler(self.handler)
        self.handler.close()
        return False
