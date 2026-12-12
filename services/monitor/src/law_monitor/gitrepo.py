"""git calls (subprocess). Repositories are partial clones without a work tree (bare, --filter=blob:none).

- Without a work tree no pull or reset is needed; fetch with '+refs/heads/*:refs/heads/*' accepts force pushes as is.
- File content (blobs) is fetched from the remote on first read (only target files, far smaller than the whole repository).
"""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

ZERO = '0' * 40


class GitError(RuntimeError):
    pass


@dataclass(frozen=True)
class Change:
    status: str  # A, M, D, R (T and C are treated as M and A)
    old_path: str | None
    new_path: str | None
    old_blob: str  # ZERO when absent
    new_blob: str


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    subject: str
    date: str  # author date (the promulgation date in legalize-kr)


class GitRepo:
    """Thin wrapper around the git command line for a bare, partial clone."""

    def __init__(self, path: Path, *, local_only: bool = False):
        self.path = path
        self.local_only = local_only
        self._blobs: dict[str, str] = {}

    def run(self, *args: str, cwd: Path | None = None) -> str:
        env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'LC_ALL': 'C'}
        if self.local_only:
            env.update(GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='')
        out = subprocess.run(['git', *args], cwd=cwd or self.path, env=env, capture_output=True, check=False)
        if out.returncode != 0:
            raise GitError(
                f'git {" ".join(args[:3])} 실패 ({out.returncode}): {out.stderr.decode(errors="replace").strip()}'
            )
        return out.stdout.decode('utf-8', errors='replace')

    def ensure(self, url: str) -> None:
        """Partial clone when missing, fetch otherwise."""
        if not (self.path / 'HEAD').exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.run('clone', '--bare', '--filter=blob:none', '--quiet', url, str(self.path), cwd=self.path.parent)
            self.run('config', 'remote.origin.fetch', '+refs/heads/*:refs/heads/*')
            return
        self.run('fetch', '--prune', '--quiet', 'origin')

    def head(self) -> str:
        return self.run('rev-parse', 'HEAD').strip()

    def resolve(self, rev: str) -> str:
        return self.run('rev-parse', '--verify', '--quiet', '--end-of-options', f'{rev}^{{commit}}').strip()

    def has_commit(self, sha: str) -> bool:
        try:
            self.run('cat-file', '-e', f'{sha}^{{commit}}')
            return True
        except GitError:
            return False

    def is_ancestor(self, older: str, newer: str) -> bool:
        if not self.has_commit(older):
            return False
        try:
            self.run('merge-base', '--is-ancestor', older, newer)
            return True
        except GitError:
            return False

    def rev_list(self, since: str, until: str, pathspecs: list[str] | None = None) -> list[str]:
        """Commits in since..until (oldest first), chosen by the commit graph rather than dates (commit dates are promulgation dates)."""
        args = ['rev-list', '--reverse', '--no-merges', f'{since}..{until}']
        if pathspecs:
            args += ['--', *pathspecs]
        return self.run(*args).split()

    def info(self, sha: str) -> CommitInfo:
        out = self.run('log', '-1', '--format=%H%x00%s%x00%aI', sha)
        full, subject, date = out.rstrip('\n').split('\x00')
        return CommitInfo(full, subject, date)

    def changes(self, sha: str, pathspecs: list[str] | None = None) -> list[Change]:
        """Return the file changes of one commit (with renames), limited to ``pathspecs``."""
        args = ['diff-tree', '-r', '-M', '--root', '--no-commit-id', '-z', sha]
        if pathspecs:
            args += ['--', *pathspecs]
        fields = self.run(*args).split('\x00')
        out, i = [], 0
        while i < len(fields) and fields[i]:
            meta = fields[i].lstrip(':').split()
            _, _, old_blob, new_blob, status = meta
            kind = status[0]
            if kind in 'RC':
                old_path, new_path = fields[i + 1], fields[i + 2]
                i += 3
                if kind == 'C':
                    old_path, old_blob, kind = None, ZERO, 'A'
            else:
                path = fields[i + 1]
                i += 2
                old_path = None if kind == 'A' else path
                new_path = None if kind == 'D' else path
                kind = 'M' if kind == 'T' else kind
            out.append(Change(kind, old_path, new_path, old_blob, new_blob))
        return out

    def ls_tree(self, rev: str) -> list[tuple[str, str]]:
        """Full list of (path, blob) without fetching content."""
        out = []
        for entry in self.run('ls-tree', '-r', '-z', '--full-tree', rev).split('\x00'):
            if not entry:
                continue
            meta, path = entry.split('\t', 1)
            _, kind, blob = meta.split()
            if kind == 'blob':
                out.append((path, blob))
        return out

    def blob(self, sha: str) -> str:
        if sha not in self._blobs:
            self._blobs[sha] = self.run('cat-file', 'blob', sha)
        return self._blobs[sha]
