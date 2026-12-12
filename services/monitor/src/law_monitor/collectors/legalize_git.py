"""Collector for the legalize-kr (laws) and admrule-kr (administrative rules) git repositories.

- For each commit from the cursor to HEAD that touches target files, one event per file (one commit = one amendment).
- No date filter: legalize-kr commit dates are promulgation dates, so a commit that arrived today can carry a past date.
- When the cursor commit is not an ancestor of HEAD (history rewritten by a force push), HEAD content is compared with the blobs in the items table.
- Attachment lists in the front matter are compared without links (every amendment changes all attachment links).
"""

import difflib
import json
import logging
from collections.abc import Callable, Collection
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from law_monitor import articles, frontmatter
from law_monitor.collectors.base import CollectResult, RunContext
from law_monitor.config import Config
from law_monitor.events import EventStore, make_event_id
from law_monitor.gitrepo import ZERO, CommitInfo, GitError, GitRepo
from law_monitor.paths import Paths
from law_monitor.state import ItemState, State

log = logging.getLogger('law_monitor.legalize_git')


@dataclass(frozen=True)
class Version:
    path: str
    blob: str
    meta: dict
    body: str
    text: str


class LawMatcher:
    """Law files in legalize-kr (kr/<law name>/<law|decree|rule>.md); the path identifies the law."""

    kind = 'law'

    def __init__(self, config: Config):
        self.config = config
        self.selected_paths: frozenset[str] | None = None
        self.disabled_paths: frozenset[str] = frozenset()

    def pathspecs(self) -> list[str] | None:
        return [f'kr/{law.name}/' for law in self.config.laws] or None

    def prefilter(self, path: str) -> bool:
        parts = path.split('/')
        return (
            len(parts) == 3
            and parts[0] == 'kr'
            and parts[2].endswith('.md')
            and self.config.law_category(parts[1]) is not None
            and (self.selected_paths is None or path in self.selected_paths)
        )

    def categories(self, v: Version) -> list[int]:
        cat = self.config.law_category(v.path.split('/')[1])
        return [cat] if cat else []

    def item_id(self, v: Version) -> str:
        return v.path

    def target(self, v: Version) -> dict:
        m = v.meta
        return {'law_name': m.get('제목'), 'item_id': v.path, 'law_id': m.get('법령ID'), 'status': m.get('상태')}

    def dates(self, v: Version) -> dict:
        return {'promulgation': v.meta.get('공포일자'), 'effective': v.meta.get('시행일자')}

    def change_type(self, old: Version | None, new: Version | None) -> str:
        if old is None:
            return 'law_new'
        if new is None or (new.meta.get('상태') == '폐지' and old.meta.get('상태') != '폐지'):
            return 'law_repealed'
        return 'law_amended'


class AdmruleMatcher:
    """Administrative rule files in admrule-kr ({agency path}/{kind}/{rule name}/본문.md); the rule ID identifies the rule, since a renamed ministry changes the path."""

    kind = 'admrule'

    def __init__(self, config: Config):
        self.config = config

    def pathspecs(self) -> list[str] | None:
        return None  # path not known in advance -> prefilter + front matter

    def prefilter(self, path: str) -> bool:
        """Filter by path before fetching content: the ministry folder is in the path and the folder name (= rule name) matches a rule."""
        parts = path.split('/')
        if len(parts) < 3 or parts[-1] != '본문.md':
            return False
        folder = parts[-2]
        names = {folder, folder.rsplit('_', 1)[0]}  # colliding names get _<issue number> appended
        agencies = self.config.admrule_agencies & set(parts[:-2])
        return any(self.config.admrule_categories(a, n) for a in agencies for n in names)

    def categories(self, v: Version) -> list[int]:
        return self.config.admrule_categories(str(v.meta.get('소관부처명') or ''), str(v.meta.get('행정규칙명') or ''))

    def item_id(self, v: Version) -> str:
        return str(v.meta.get('행정규칙ID') or v.meta.get('행정규칙일련번호') or v.path)

    def target(self, v: Version) -> dict:
        return {'law_name': v.meta.get('행정규칙명'), 'item_id': self.item_id(v), 'agency': v.meta.get('소관부처명')}

    def dates(self, v: Version) -> dict:
        return {'promulgation': v.meta.get('발령일자'), 'effective': v.meta.get('시행일자')}

    def change_type(self, old: Version | None, new: Version | None) -> str:
        return 'admrule_new' if old is None else 'admrule_amended'  # deletion is amended + removed


class LegalizeGitCollector:
    """Collector over a legalize-kr or admrule-kr git clone: turns new commits into change events."""

    # collect and replay need enrichment from the Ministry of Government Legislation (bootstrap does not)
    needs_lawgo = True
    paused_law_marker = 'daily-paused-law-cursors'

    def __init__(self, name: str, repo_key: str, matcher: LawMatcher | AdmruleMatcher, enricher=None):
        self.name, self.repo_key, self.matcher = name, repo_key, matcher
        self.enricher = enricher  # law_monitor.enrich.LawGoEnricher (no enrichment when absent)
        self.failed_paths_marker = f'{repo_key}-failed-frontmatter-paths'

    def has_baseline(self, state: State) -> bool:
        return state.cursor(self.repo_key) is not None

    def _repo(self, ctx: RunContext) -> GitRepo:
        repo = GitRepo(ctx.paths.repos / self.repo_key)
        repo.ensure(ctx.config.repos[self.repo_key])
        return repo

    def collect(self, ctx: RunContext) -> CollectResult:
        """Turn commits since the cursor into events (or store a baseline in bootstrap mode) and return the result."""
        repo = self._repo(ctx)
        head = repo.head()
        if ctx.mode == 'bootstrap':
            return self._baseline(ctx, repo, head)
        cursor = ctx.state.cursor(self.repo_key)
        scope_marker = 'daily-law-paths'
        scope = None
        previous = None
        paused: dict[str, str] = {}
        recovered: dict[str, str] = {}
        failed_paths = set(json.loads(ctx.state.baseline(self.failed_paths_marker) or '[]'))
        if isinstance(self.matcher, LawMatcher):
            scope = '\n'.join(sorted(self.matcher.selected_paths)) if self.matcher.selected_paths is not None else '*'
            previous = ctx.state.baseline(scope_marker)
            paused = json.loads(ctx.state.baseline(self.paused_law_marker) or '{}')
            if cursor:
                for path in self.matcher.disabled_paths:
                    paused.setdefault(path, cursor)
            recovered = {path: since for path, since in paused.items() if self.matcher.prefilter(path)}
        rescan = scope is not None and scope != previous and (scope != '*' or previous is not None)
        if cursor == head and not rescan and not paused and not failed_paths:
            return CollectResult(cursors={self.repo_key: head})
        build = _Builder(self, ctx.paths, ctx.now, repo, ctx.state.items(self.name))
        build.deferred_paths.update(failed_paths)
        on_history = bool(cursor and (cursor == head or repo.is_ancestor(cursor, head)))
        if cursor and recovered:
            build.backfill(recovered, cursor if on_history else head)
        if cursor and on_history:
            for sha in repo.rev_list(cursor, head, self.matcher.pathspecs()):
                build.commit(sha)
        else:
            log.warning(
                '%s: 커서 커밋 %s이 지금 저장소 이력에 없음 (강제 푸시로 이력 재구성?). 내용 비교로 대신함',
                self.repo_key,
                (cursor or '')[:12],
            )
        if rescan or not on_history:
            baseline_exclusions = None
            if rescan and previous != '*':
                baseline_exclusions = set((previous or '').splitlines()) | recovered.keys()
            build.compare_with_head(head, baseline_new_except=baseline_exclusions)
        retry_paths = {path for path in failed_paths if self.matcher.prefilter(path)}
        if retry_paths:
            build.compare_with_head(head, retry_paths)
        result = build.result()
        result.baselines[self.failed_paths_marker] = json.dumps(
            sorted((build.deferred_paths - retry_paths) | build.file_failures.keys()), ensure_ascii=False
        )
        result.cursors = {self.repo_key: head}
        if rescan and scope is not None:
            result.baselines[scope_marker] = scope
        if paused:
            result.baselines[self.paused_law_marker] = json.dumps(
                {path: since for path, since in paused.items() if path not in recovered},
                ensure_ascii=False,
            )
        return result

    def replay(self, ctx: RunContext, since: str, until: str) -> tuple[CollectResult, str, str]:
        """Rebuild the since..until window without reading or changing state (cursor, items).

        ``since`` and ``until`` may be names such as 'abc^' or 'HEAD'; the actual commit hashes are returned too
        (for the result folder name).
        """
        repo = self._repo(ctx)
        since_sha, until_sha = repo.resolve(since), repo.resolve(until)
        build = _Builder(self, ctx.paths, ctx.now, repo, {}, replay=True)
        for sha in repo.rev_list(since_sha, until_sha, self.matcher.pathspecs()):
            build.commit(sha)
        result = build.result()
        result.items, result.removed = [], []
        return result, since_sha, until_sha

    def replay_amendment(
        self,
        paths: Paths,
        repo_path: Path | None,
        path: str,
        commit: str,
        now: Callable[[], datetime],
        *,
        output_dir: Path | None = None,
    ) -> Path:
        """Replay a single amendment from local Git objects without advancing monitor state."""
        if not self.matcher.prefilter(path):
            raise ValueError('설정에 포함된 법령 파일 경로를 지정하세요')
        repo = GitRepo(repo_path or paths.repos / self.repo_key, local_only=True)
        sha = repo.resolve(commit)
        parent = repo.resolve(f'{sha}^')
        output_paths = Paths(output_dir) if output_dir is not None else paths
        replay_dir = output_paths.replay / 'amendments' / f'{parent[:8]}_{sha[:8]}'
        if output_dir is not None:
            output_paths = Paths(replay_dir)
            monitor_data = paths.data.resolve()
            if any(folder.resolve().is_relative_to(monitor_data) for folder in (replay_dir, output_paths.files)):
                raise ValueError('monitor 데이터 밖의 별도 임시 폴더를 지정하세요')
        changes = repo.changes(sha, [f':(literal){path}'])
        build = _Builder(self, output_paths, now, repo, {}, replay=True)
        if len(changes) != 1 or changes[0].old_path != path or changes[0].new_path != path:
            raise ValueError('지정한 커밋에서 기존 파일의 개정을 찾을 수 없습니다')
        change = changes[0]
        old, new = build.version(path, change.old_blob), build.version(path, change.new_blob)
        if old is None or new is None or self.matcher.change_type(old, new) != 'law_amended':
            raise ValueError('지정한 커밋에서 기존 파일의 개정을 찾을 수 없습니다')
        replay_id = make_event_id(self.name, path, f'amendment:{old.blob}:{new.blob}')
        store = EventStore(output_paths.home, replay_dir, dated=False)
        saved = replay_dir / f'{replay_id}.json'
        if saved.is_file():
            return saved
        build.emit(path, old, new, repo.info(sha), event_id=replay_id)
        event = build.events.get(replay_id)
        if event is None:
            raise ValueError('지정한 커밋에서 내용 변경을 찾을 수 없습니다')
        return store.write(event, build.diffs.get(replay_id))

    def _baseline(self, ctx: RunContext, repo: GitRepo, head: str) -> CollectResult:
        build = _Builder(self, ctx.paths, ctx.now, repo, {})
        found = build.scan(head)
        for v in found.values():
            build.save(v)
        items = [ItemState(self.name, key, v.blob, v.blob, v.path) for key, v in found.items()]
        items.extend(item for item in ctx.state.items(self.name).values() if item.file_path in build.file_failures)
        baselines = {self.failed_paths_marker: json.dumps(sorted(build.file_failures), ensure_ascii=False)}
        if isinstance(self.matcher, LawMatcher):
            baselines[self.paused_law_marker] = '{}'
        log.info('%s: 기준점 %s, 대상 파일 %d개', self.repo_key, head[:12], len(items))
        return CollectResult(
            cursors={self.repo_key: head},
            items=items,
            replace_sources=[self.name],
            baselines=baselines,
            file_failures=build.file_failures,
        )


@dataclass
class _Builder:
    collector: LegalizeGitCollector
    paths: Paths
    now: Callable[[], datetime]
    repo: GitRepo
    current: dict[str, ItemState]
    replay: bool = False
    events: dict[str, dict] = field(default_factory=dict)
    diffs: dict[str, str] = field(default_factory=dict)
    touched: set[str] = field(default_factory=set)
    baselines_added: int = 0
    file_failures: dict[str, str] = field(default_factory=dict)
    deferred_paths: set[str] = field(default_factory=set)

    @property
    def m(self):
        return self.collector.matcher

    def version(self, path: str | None, blob: str) -> Version | None:
        if not path or blob == ZERO:
            return None
        text = self.repo.blob(blob)
        meta, body = self._split(path, text)
        return Version(path, blob, meta, body, text)

    def _split(self, path: str, text: str) -> tuple[dict, str]:
        try:
            return frontmatter.split(text)
        except frontmatter.FrontmatterError as exc:
            self.file_failures[path] = str(exc)
            log.warning('%s: %s', path, exc)
            raise

    def save(self, v: Version) -> str:
        """Copy of file content at data/files/<blob>.md (for comparison after force pushes and event old/new files)."""
        path = self.paths.files / f'{v.blob}.md'
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(v.text, encoding='utf-8')
        return self.paths.rel(path)

    def from_item(self, item: ItemState) -> Version | None:
        snapshot = self.paths.files / f'{item.version_key}.md'
        try:
            text = snapshot.read_text(encoding='utf-8') if snapshot.exists() else self.repo.blob(item.version_key)
        except GitError:
            log.warning('%s: 이전 내용을 찾을 수 없음 (%s)', item.item_id, item.version_key[:12])
            return None
        meta, body = self._split(item.file_path, text)
        return Version(item.file_path, item.version_key, meta, body, text)

    def scan(self, rev: str, paths: set[str] | None = None) -> dict[str, Version]:
        out = {}
        for path, blob in self.repo.ls_tree(rev):
            if (paths is not None and path not in paths) or not self.m.prefilter(path):
                continue
            if paths is None and (path in self.deferred_paths or path in self.file_failures):
                continue
            try:
                v = self.version(path, blob)
            except frontmatter.FrontmatterError:
                continue
            if v and self.m.categories(v):
                out[self.m.item_id(v)] = v
        return out

    def backfill(self, recovered: dict[str, str], until: str) -> None:
        """Replay paused paths from their saved cursor before processing the shared range."""
        by_commit: dict[str, list[str]] = {}
        for path, since in recovered.items():
            by_commit.setdefault(since, []).append(path)
        for since, paths in by_commit.items():
            if since == until:
                continue
            if not self.repo.is_ancestor(since, until):
                log.warning('%s: 비활성 범위 커밋을 찾을 수 없음. 현재 내용으로 비교합니다', self.collector.repo_key)
                self.compare_with_head(until, set(paths))
                continue
            for sha in self.repo.rev_list(since, until, paths):
                self.commit(sha, paths=paths)

    def commit(self, sha: str, *, paths: list[str] | None = None) -> None:
        """Turn one commit's changes to target files into events, deferring files whose front matter cannot be read."""
        groups: dict[str, list[Version | None]] = {}
        for ch in self.repo.changes(sha, paths if paths is not None else self.m.pathspecs()):
            if not any(self.m.prefilter(p) for p in (ch.old_path, ch.new_path) if p):
                continue
            old_path, new_path = ch.old_path, ch.new_path
            if isinstance(self.m, LawMatcher) and self.m.selected_paths is not None:
                old_path = old_path if old_path and self.m.prefilter(old_path) else None
                new_path = new_path if new_path and self.m.prefilter(new_path) else None
            change_paths = {p for p in (old_path, new_path) if p}
            if change_paths & (self.deferred_paths | self.file_failures.keys()):
                self.deferred_paths.update(change_paths)
                continue
            try:
                old, new = self.version(old_path, ch.old_blob), self.version(new_path, ch.new_blob)
            except frontmatter.FrontmatterError:
                self.deferred_paths.update(change_paths)
                continue
            old = old if old and self.m.categories(old) else None
            new = new if new and self.m.categories(new) else None  # dropped from the targets counts as removed
            if old is None and new is None:
                continue
            ref = new or old
            assert ref is not None  # when both are None it was skipped above
            pair = groups.setdefault(self.m.item_id(ref), [None, None])
            pair[0] = pair[0] or old  # deletion + addition (same ID) in one commit -> one change
            pair[1] = new or pair[1]
        if groups:
            info = self.repo.info(sha)
            for key, (old, new) in groups.items():
                self.emit(key, old, new, info)

    def compare_with_head(
        self, head: str, paths: set[str] | None = None, *, baseline_new_except: Collection[str] | None = None
    ) -> None:
        """Seed untracked files during a scope rescan, except paths recovered from a pause."""
        found = self.scan(head, paths)
        for key, new in found.items():
            item = self.current.get(key)
            if item is None and baseline_new_except is not None and key not in baseline_new_except:
                self._track(key, new)
                self.baselines_added += 1
            elif item is None or item.version_key != new.blob:
                self.emit(key, None, new, None)
        missing = [
            key
            for key, item in self.current.items()
            if key not in found
            and item.file_path not in self.file_failures
            and (paths is not None or item.file_path not in self.deferred_paths)
            and self.m.prefilter(item.file_path)
            and (paths is None or item.file_path in paths)
        ]
        for key in missing:
            self.emit(key, None, None, None)

    def emit(
        self,
        key: str,
        old: Version | None,
        new: Version | None,
        commit: CommitInfo | None,
        *,
        event_id: str | None = None,
    ) -> None:
        """Write the change event for one document, unless only its path or links changed."""
        if old is None and key in self.current:
            try:
                old = self.from_item(self.current[key])
            except frontmatter.FrontmatterError:
                return
        if old is None and new is None:
            self._forget(key)
            return
        if old and new:
            same = old.body == new.body and not frontmatter.meta_changes(old.meta, new.meta)
            if old.blob == new.blob or (same and frontmatter.is_empty(_attachments(old, new))):
                self._track(key, new)  # path move, link-only change or recommit of the current snapshot: no event
                return

        ref = new or old
        assert ref is not None  # when both are None it ended above (without new, ref is old)
        cats = self.m.categories(ref)
        version_key = new.blob if new else f'removed:{ref.blob}'
        event_id = event_id or make_event_id(self.collector.name, key, version_key)
        old_body, new_body = (old.body if old else ''), (new.body if new else '')
        diff_text = '\n'.join(
            difflib.unified_diff(
                old_body.splitlines(),
                new_body.splitlines(),
                fromfile=f'a/{old.path}' if old else '/dev/null',
                tofile=f'b/{new.path}' if new else '/dev/null',
                lineterm='',
            )
        )
        event = {
            'event_id': event_id,
            'detected_at': self.now().isoformat(timespec='seconds'),
            'category': cats[0] if cats else None,
            'categories': cats,
            'source': self.collector.name,
            'change_type': self.m.change_type(old, new),
            'removed': new is None,
            'target': self.m.target(ref),
            'dates': self.m.dates(ref),
            'old': self._side(old),
            'new': self._side(new),
            'diff': {'kind': 'unified_text', 'path': None, 'chunks': articles.chunk_diffs(old_body, new_body)},
            'meta_changes': frontmatter.meta_changes(old.meta, new.meta) if old and new else {},
            'attachments': _attachments(old, new),
            'context': {
                'amendment_text': None,  # filled from the Ministry of Government Legislation API
                'amendment_reason': None,
                'source_url': ref.meta.get('출처'),
                'repo': self.collector.repo_key,
                'commit': asdict(commit) if commit else None,
                'addenda_added': articles.added_addenda(old_body, new_body) if old and new else [],
                'fallback': None if commit else 'content_compare',
            },
        }
        if self.replay:
            event['replay'] = True
        extra = []
        # source text and appended tables/forms from the Ministry of Government Legislation (failure raises -> collector fails, cursor unchanged)
        if self.collector.enricher is not None:
            extra = self.collector.enricher.enrich(self.m.kind, event, old, new, self.paths)
        self.events[event_id] = event
        if diff_text:
            self.diffs[event_id] = diff_text
        for ev, text in extra:
            self.events[ev['event_id']] = ev
            if text:
                self.diffs[ev['event_id']] = text
        if new:
            self._track(key, new)
        else:
            self._forget(key)

    def _side(self, v: Version | None) -> dict | None:
        return None if v is None else {'version_key': v.blob, 'file': self.save(v), 'path': v.path}

    def _track(self, key: str, v: Version) -> None:
        self.save(v)
        self.current[key] = ItemState(self.collector.name, key, v.blob, v.blob, v.path)
        self.touched.add(key)

    def _forget(self, key: str) -> None:
        self.current.pop(key, None)
        self.touched.add(key)

    def result(self) -> CollectResult:
        name = self.collector.name
        return CollectResult(
            events=list(self.events.values()),
            diffs=self.diffs,
            items=[self.current[k] for k in sorted(self.touched) if k in self.current],
            removed=[(name, k) for k in sorted(self.touched) if k not in self.current],
            baselines_added=self.baselines_added,
            file_failures=self.file_failures,
        )


def _attachments(old: Version | None, new: Version | None) -> dict:
    return frontmatter.attachment_changes(
        old.meta.get('첨부파일') if old else [], new.meta.get('첨부파일') if new else []
    )


def default_collectors(config: Config, enricher=None) -> list[LegalizeGitCollector]:
    return [
        LegalizeGitCollector('legalize_law', 'legalize-kr', LawMatcher(config), enricher),
        LegalizeGitCollector('legalize_admrule', 'admrule-kr', AdmruleMatcher(config), enricher),
    ]
