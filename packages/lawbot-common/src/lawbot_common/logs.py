"""Service logging: one '[tag] message' line per record on standard output.

launchd appends the output to its log file. The format matches the former print output, so reading the
production logs does not change. Question text and tokens are never logged.
"""

import logging
import sys


class _Stdout(logging.StreamHandler):
    """Write to the current sys.stdout (follows test capture and launchd redirection)."""

    @property
    def stream(self):
        return sys.stdout

    @stream.setter
    def stream(self, value):  # assigned by StreamHandler.__init__; ignored
        pass


def logger(name, tag):
    """Return the ``name`` logger ('lawbot', 'lawbot_model_server').

    The first call attaches a '[tag] message' handler at INFO level.
    """
    log = logging.getLogger(name)
    if not any(isinstance(h, _Stdout) for h in log.handlers):
        h = _Stdout()
        h.setFormatter(logging.Formatter(f'[{tag}] %(message)s'))
        log.addHandler(h)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log
