"""Answer feedback (👍 and flag) storage on the web app side.

Keeps the full input of each finished turn (question, context articles, system prompt, raw answer, verdicts,
measurements) in memory. Persist selected turns to the configured SQLite DB or legacy JSONL file.
Keep question text out of request and console logs. This module imports neither the web server (fastapi) nor
model libraries (mlx, torch); tests/test_feedback.py checks this.
"""

import fcntl
import hashlib
import json
import os
import subprocess
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

from lawbot import manifest, security
from lawbot.paths import ROOT
from lawbot_common.logs import logger

log = logger('lawbot', 'lawbot')

DEFAULT_DIR = ROOT / 'feedback'  # .gitignore
REASONS = {'검색 오류': 'retrieval', '답변 오류': 'answer', '불필요한 거절': 'false_refusal', '기타': 'other'}
TURNS_PER_SESSION = 50  # keep only recent turns per session (memory limit)
MAX_SESSIONS = 200  # old sessions are dropped in LRU order
DEDUP_S = 2.0  # the same button on the same answer again within this window (double click) is not saved
HIT_FIELDS = (
    'law',
    'article_id',
    'title',
    'doc',
    'score',
    'rerank_score',
    'emb_rank',
    'kind',
    'parent_law',
    'definition_item',
)
TIMING_FIELDS = (
    'search',
    'rerank',
    'decree_search',
    'decree_rerank',
    'load',
    'ttft',
    'first_text',
    'total',
    'gen_tokens',
    'finish',
)


def enabled(env=None):
    """LAWBOT_FEEDBACK: only '0' (default) or '1'."""
    env = os.environ if env is None else env
    value = (env.get('LAWBOT_FEEDBACK') or '0').strip()
    if value not in ('0', '1'):
        raise ValueError(f'LAWBOT_FEEDBACK은 0 또는 1: {value!r}')
    return value == '1'


def feedback_dir(env=None):
    """LAWBOT_FEEDBACK_DIR (relative to the repo root), else feedback/."""
    env = os.environ if env is None else env
    value = (env.get('LAWBOT_FEEDBACK_DIR') or '').strip()
    if not value:
        return DEFAULT_DIR
    p = Path(value).expanduser()
    return p if p.is_absolute() else ROOT / p


def check_private(path, what='LAWBOT_FEEDBACK_DIR', folder=True):
    """Check that a path inside the repo is covered by .gitignore.

    The repo is public, so files containing question text must never be committed. Paths outside the
    repo pass as is. Raises RuntimeError when the path is not ignored or cannot be checked.
    With ``folder=False`` the path is a file.
    """
    path = Path(path).resolve()
    root = ROOT.resolve()
    if path != root and root not in path.parents:
        return
    probe = (
        path / 'feedback_check.jsonl' if folder else path
    )  # a folder that does not exist yet does not match patterns like 'feedback/', so ask about a file inside it
    try:
        r = subprocess.run(
            ['git', 'check-ignore', '-q', '--no-index', str(probe)], cwd=root, capture_output=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(
            f'{what}가 .gitignore에 걸리는지 확인하지 못했습니다 ({type(e).__name__}). '
            '레포 밖의 절대 경로를 지정하세요.'
        ) from e
    if r.returncode != 0:  # 1: not ignored, 128: git error (not a repository, etc.)
        raise RuntimeError(
            f'{what}가 레포 안에서 .gitignore에 걸리지 않는 경로입니다: {path}. '
            '질문 원문이 커밋될 수 있어 실행을 거부합니다. 레포 밖의 절대 경로나 feedback/를 쓰세요.'
        )


_commit = None


def commit():
    """Return the repo's git rev-parse HEAD (computed once), or None when unknown."""
    global _commit
    if _commit is None:
        try:
            r = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True, timeout=10)
            _commit = r.stdout.strip() if r.returncode == 0 else ''
        except OSError, subprocess.SubprocessError:
            _commit = ''
    return _commit or None


def from_env(env=None, *, db: Path | None = None):
    """Build the enabled feedback sink, using the already validated DB when present."""
    env = os.environ if env is None else env
    if db is not None and (env.get('LAWBOT_FEEDBACK_DIR') or '').strip():
        raise ValueError(
            'LAWBOT_DB를 쓰려면 LAWBOT_FEEDBACK_DIR를 비우세요. '
            '기존 JSONL은 uv run python -m lawbot_tools.migrate_csv_to_sqlite feedback으로 옮기세요.'
        )
    if not enabled(env):
        return None
    if db is not None:
        return Feedback(db=db)
    d = feedback_dir(env)
    check_private(d)
    return Feedback(d)


# ---- Turn records ----
def turn_id(session, n, request_id):
    """Hash of session + assistant index + request id; a retry that produces a new answer at the same index gets a new turn_id."""
    return hashlib.sha256(f'{session}:{n}:{request_id}'.encode()).hexdigest()[:16]


def cite_details(app, raw, hits):
    """Citation verdicts as [{law, article_id, verdict}] (None when checking fails)."""
    try:
        from lawbot import citation

        return [
            {'law': law, 'article_id': no, 'verdict': v}
            for law, no, v, _ in citation.check(citation.citations(raw), hits, citation.article_keys(app.retriever))
        ]
    except Exception:
        return None


def jsonable(v):
    """numpy value -> Python value (scores and ranks of hits)."""
    return v.item() if hasattr(v, 'item') else v


def decree_settings(app):
    dc = getattr(app, 'decree', None)
    return {'tau': dc.tau, 'k': dc.k} if dc is not None else None


def turn_record(app, question, hits, raw, shown, st):
    """One turn to save (label, reason, feedback_id, ts and turn_id are added when saving)."""
    release_id = getattr(app, 'corpus_release_id', None)
    m = manifest.for_app(app)
    system = st.get('_system')
    if system is None:
        from lawbot.service import system_text

        system = system_text(app.profile)
    articles_sha = getattr(app.retriever, 'articles_sha256', None)
    if release_id:
        articles_sha = app.articles_sha256
    elif not articles_sha:
        articles_sha = manifest.sha256(app.profile.articles)
    return {
        'question': question,
        'hits': [{k: jsonable(h[k]) for k in HIT_FIELDS if k in h} for h in hits],
        'system': system,
        'answer_raw': raw,
        'answer_shown': shown,
        'model': app.profile.model.key,
        'refused': st.get('refused'),
        'n_cited': st.get('n_cited'),
        'citations': cite_details(app, raw, hits),
        'timing': {k: st.get(k) for k in TIMING_FIELDS},
        'decree': decree_settings(app),
        'n_decree': st.get('n_decree'),
        'instance': security.instance_name(),
        'mode': getattr(app, 'llm_mode', 'api'),
        'profile': app.profile.name,
        'dataset_version': m.get('dataset_version') if m else None,
        'commit': commit(),
        'request_id': st.get('request_id'),
        'articles_sha256': articles_sha,
        'emb_model': app.profile.emb_model,
        'rerank_model': getattr(app.reranker, 'model', None),
        'chat_model': app.profile.model.model,
        'system_sha256': hashlib.sha256(system.encode()).hexdigest(),
        'corpus_release_id': release_id,
    }


class FeedbackWriteError(RuntimeError):
    """The configured feedback sink could not persist the record."""


class Feedback:
    """Keep recent turns in memory and persist feedback to one configured sink."""

    def __init__(self, folder=DEFAULT_DIR, *, db: Path | None = None):
        self.folder = Path(folder)
        self.db = db
        self.turns = OrderedDict()  # session -> OrderedDict(assistant index -> (turn_id, record))
        self.recent = {}  # (turn_id, liked) -> last time received
        self.counts = OrderedDict()  # session -> next index
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()

    def remember(self, session, n, record):
        """Keep a finished turn. A turn at the same index (retry or a new answer after undo) replaces the record."""
        if session is None:
            return
        with self.lock:
            turns = self.turns.setdefault(session, OrderedDict())
            self.turns.move_to_end(session)
            turns[n] = (turn_id(session, n, record['request_id']), record)
            turns.move_to_end(n)
            while len(turns) > TURNS_PER_SESSION:
                turns.popitem(last=False)
            while len(self.turns) > MAX_SESSIONS:
                self.turns.popitem(last=False)

    def save_row(self, tid, record, lab, key, now):
        """Persist a record once per deduplication window and return it if saved."""
        with self.write_lock:
            last = self.recent.get((tid, key))
            row = None
            if last is None or now - last >= DEDUP_S:
                row = {
                    'feedback_id': uuid.uuid4().hex,
                    'turn_id': tid,
                    'ts': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                    'label': lab[0],
                    'reason': lab[1],
                } | record
                self.write(row)
            self.recent[(tid, key)] = now
            if len(self.recent) > 1000:
                cutoff = now - DEDUP_S
                self.recent = {k: t for k, t in self.recent.items() if t >= cutoff}
            return row

    def remember_turn(self, session, record):
        """Store a finished turn at the session's next index and return its turn_id."""
        with self.lock:
            n = self.counts.pop(session, 0)
            self.counts[session] = n + 1
            while len(self.counts) > MAX_SESSIONS:
                self.counts.popitem(last=False)
        self.remember(session, n, record)
        return turn_id(session, n, record['request_id'])

    def save(self, session, tid, label, reason=None, now=None):
        """Handle one button press. ``label``: like, flag or cleared; for flag, ``reason`` is a REASONS value (retrieval, ...).

        Returns the saved row, or None when the same button repeats within DEDUP_S. Unknown labels or
        reasons raise ValueError; a turn_id not in this session raises LookupError.
        """
        if label not in ('like', 'flag', 'cleared') or (reason not in REASONS.values() if label == 'flag' else reason):
            raise ValueError(f'알 수 없는 피드백: {label!r}, {reason!r}')
        with self.lock:
            found = next((t for t in self.turns.get(session, {}).values() if t[0] == tid), None)
        # answers from before an app restart or another session: screen text alone is not saved (no context articles)
        if found is None:
            raise LookupError('기록이 없는 답변')
        now = time.monotonic() if now is None else now
        return self.save_row(tid, found[1], (label, reason), f'{label}:{reason}', now)

    def path(self):
        return self.folder / f'feedback_{time.strftime("%Y-%m")}.jsonl'

    def write(self, row):
        """Append to the configured sink or raise FeedbackWriteError."""
        if self.db is not None:
            from lawbot import feedback_store

            try:
                feedback_store.write(self.db, row)
            except (OSError, RuntimeError, feedback_store.DatabaseError) as exc:
                log.warning('경고: 피드백을 쓰지 못했습니다 (%s)', type(exc).__name__)
                raise FeedbackWriteError from exc
            return
        path = self.path()
        line = (json.dumps(row, ensure_ascii=False, default=str) + '\n').encode('utf-8')
        try:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                size = os.fstat(fd).st_size
                try:
                    remaining = memoryview(line)
                    while remaining:
                        written = os.write(fd, remaining)
                        if written == 0:
                            raise OSError('Feedback append made no progress')
                        remaining = remaining[written:]
                except OSError:
                    if len(remaining) < len(line):
                        os.ftruncate(fd, size)
                    raise
            finally:
                os.close(fd)  # closing also releases the lock
        except OSError as exc:
            log.warning('경고: 피드백을 쓰지 못했습니다 (%s)', type(exc).__name__)
            raise FeedbackWriteError from exc
