"""Model folder fingerprint (revision in /v1/models) and server git commit (commit in /health).

Fingerprint: sha256 over the relative path, size and first and last EDGE bytes of every file in the folder
(hidden files excluded), in path order. The full weights (about 15 GB for 27B) are not hashed because that
would add tens of seconds to startup; replaced folders and changed weights are still detected.
"""

import subprocess

from lawbot_common.model_revision import EDGE as EDGE
from lawbot_common.model_revision import fingerprint as fingerprint


def git_commit(repo):
    """Return the repo's 40-character HEAD commit, with '+dirty' if the work tree has changes; None outside a git repo or without git."""

    def run(*args):
        return subprocess.run(
            ['git', '-C', str(repo), *args], capture_output=True, text=True, timeout=10, check=True
        ).stdout.strip()

    try:
        head = run('rev-parse', 'HEAD')
        dirty = bool(run('status', '--porcelain', '--untracked-files=no'))
    except OSError, subprocess.SubprocessError:
        return None
    return head + ('+dirty' if dirty else '')
