"""Server for UI API integration tests (run as a separate process by test_web_integration.py).

Starts the real lawbot.web.main() with fake models. Auth and address settings are web's own; the port comes
from --port. Usage: python tests/web_server.py <port> <call log file> <token gap seconds>
"""

import runpy
import sys
import time
import types
from pathlib import Path

import lawbot.service as service
from fakes import FakeLLM, FakeOpenAI, FakeRetriever, FakeServerClient, fake_generation_probe

port, call_log, delay = sys.argv[1], Path(sys.argv[2]), float(sys.argv[3])


class SlowLLM(FakeLLM):
    """Sleep ``delay`` seconds between tokens and log one line at generation start and end (the test process checks for concurrent generation)."""

    # several tokens after the conclusion: checks that disconnects are noticed even while the concise screen text does not change
    chunks = ['【결론】\n예고해야', ' 합니다.', '\n\n【근거 조문】\n근로기준법 제26조', '\n\n【설명】\n'] + [
        '- 설명\n'
    ] * 6

    def stream(self, question, hits, system=None):
        with call_log.open('a', encoding='utf-8') as f:
            f.write(f'start {time.monotonic()}\n')
        try:
            for c in self.chunks:
                time.sleep(delay)
                yield types.SimpleNamespace(text=c)
        finally:
            with call_log.open('a', encoding='utf-8') as f:
                f.write(f'end {time.monotonic()}\n')


service.Retriever, service.LLM = FakeRetriever, SlowLLM
service.ModelServerClient, service.OpenAI = FakeServerClient, FakeOpenAI
service.probe_generation = fake_generation_probe
if '--module' in sys.argv[4:]:
    sys.argv[1:] = ['--port', port]
    runpy.run_module('lawbot.web', run_name='__main__', alter_sys=True)
else:
    from lawbot.web import main

    main(['--port', port])
