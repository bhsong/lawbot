"""Shared browser E2E helpers (e2e_stub, e2e_live): starting and cleaning up processes, login and questions, failure diagnostics.

Diagnostics are kept in tmp and only failed tests move them to results/<layer>/<time>-<test>/.
"""

import datetime
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from conftest import TEST_LLM_TOKEN, TEST_TOKEN, free_port
from lawbot_common import envfile

ROOT = Path(__file__).resolve().parents[3]
TESTS = Path(__file__).resolve().parent
USER, PW = 'tester', 'test-only-pw'  # fake value for tests only
START_TIMEOUT = 90  # until the web app has started (including article embedding)
ANSWER_TIMEOUT = 30_000  # ms until one question finishes (raised separately for e2e_live)
STUB_MODEL_REVISION = 'synthetic-e2e'


def example_env(name='.env.example'):
    """Settings from .env.example that have values (matching production; secrets and '<…>' placeholders excluded)."""
    values = envfile.read(ROOT / name, envfile.lawbot_keys) or {}
    return {k: v for k, v in values.items() if v and '<' not in v}


def clean_env(**kw):
    """Start without the developer shell's LAWBOT_* settings (the repo .env is not read either)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('LAWBOT_')}
    env.update(LAWBOT_ENV_FILE='')
    env.update(kw)
    return env


class Proc:
    """One separate process. Output goes to log_dir/<name>.log (passwords are masked in output())."""

    def __init__(self, name, args, env, log_dir):
        self.name, self.log = name, Path(log_dir) / f'{name}.log'
        with self.log.open('w') as out:
            self.p = subprocess.Popen(
                args, env=env, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, start_new_session=True
            )

    def alive(self):
        return self.p.poll() is None

    def output(self):
        return self.log.read_text(encoding='utf-8', errors='replace').replace(PW, '***')

    def wait_http(self, url, ok, timeout=START_TIMEOUT, headers=None):
        deadline = time.monotonic() + timeout
        while True:
            if not self.alive():
                pytest.fail(f'{self.name} 프로세스가 종료됨 (code {self.p.returncode})\n{self.output()}')
            try:
                if ok(httpx.get(url, timeout=1, headers=headers)):
                    return
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline:
                pytest.fail(f'{self.name}가 {timeout}초 안에 준비되지 않음\n{self.output()}')
            time.sleep(0.2)

    def stop(self):
        if self.alive():
            self.p.terminate()
            try:
                self.p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()


def start_web(log_dir, port, *, command=None, **env):
    """Start the real web app (lawbot-app, with the built UI) on 127.0.0.1:<port> and wait until the login check API returns 401.

    Without a UI build, or with one that differs from the source, the web app refuses to start and the test
    fails (CI runs npm run build first).
    """
    web = Proc(
        'web',
        [*(command or [str(Path(sys.executable).with_name('lawbot-app'))]), '--port', str(port)],
        clean_env(**(env | {'LAWBOT_USER': USER, 'LAWBOT_PW': PW})),  # the test login overrides values from .env
        log_dir,
    )
    ready = False
    try:
        web.wait_http(f'http://127.0.0.1:{port}/api/me', lambda r: r.status_code == 401)
        ready = True
        return web
    finally:
        if not ready:
            web.stop()


class Stack:
    """A web app, a generation-only HTTP fake, and the real embedding/rerank app with fake models."""

    def __init__(self, tmp, read_timeout, example='.env.example', *, web_command=None, capture_wire=False, **extra_env):
        self.tmp, self.ms, self.chat, self.mode, self.n = tmp, None, None, None, 0
        self.token, self.chat_token = TEST_TOKEN, TEST_LLM_TOKEN
        self.ms_port, self.chat_port, self.web_port = free_port(), free_port(), free_port()
        self.url = f'http://127.0.0.1:{self.web_port}'
        self.ms_url = f'http://127.0.0.1:{self.ms_port}'
        self.chat_url = f'http://127.0.0.1:{self.chat_port}'
        self.request_log = tmp / 'requests.jsonl'
        self.model_wire = tmp / 'model-wire.jsonl'
        self.chat_wire = tmp / 'chat-wire.jsonl'
        self.wire_order = tmp / 'wire-order'
        self.capture_wire = capture_wire
        self.serve = {
            key: value
            for key, value in example_env().items()
            if key in ('LAWBOT_SERVE_EMBEDDING', 'LAWBOT_SERVE_RERANK')
        }
        web_env = {k: v for k, v in example_env(example).items() if not k.startswith('LAWBOT_SERVE_')}
        web_env.update(
            LAWBOT_MODEL_SERVER=self.ms_url,
            LAWBOT_MODEL_TOKEN=self.token,
            LAWBOT_LLM_BASE_URL=self.chat_url + '/v1',
            LAWBOT_LLM_API_KEY=self.chat_token,
            LAWBOT_EMBED_CACHE='0',
            LAWBOT_REQUEST_LOG=str(self.request_log),
            LAWBOT_FEEDBACK='0',
            LAWBOT_MODEL_READ_TIMEOUT=str(read_timeout),
            LAWBOT_MODEL_SERVER_WAIT='30',
        )
        web_env.update(extra_env)
        self.web_env = web_env
        self.chat_model = web_env.get('LAWBOT_PRO_MODEL', 'qwen3.8-27b-4bit')
        self.web = None
        try:
            self.ms = Proc(
                'model-server',
                [sys.executable, str(TESTS / 'e2e_model_server.py'), str(self.ms_port), 'models'],
                clean_env(
                    LAWBOT_MODEL_TOKEN=self.token,
                    LAWBOT_TEST_MODEL_REVISION=STUB_MODEL_REVISION,
                    **(
                        {'LAWBOT_TEST_WIRE': str(self.model_wire), 'LAWBOT_TEST_WIRE_ORDER': str(self.wire_order)}
                        if capture_wire
                        else {}
                    ),
                    **self.serve,
                ),
                self.tmp,
            )
            self.ms.wait_http(
                self.ms_url + '/health',
                lambda response: response.status_code == 200 and response.json().get('ready'),
                headers={'Authorization': f'Bearer {self.token}'},
            )
            self.ensure('normal')
            self.web = start_web(tmp, self.web_port, command=web_command, **web_env)
        finally:
            if self.web is None:
                self.stop()

    def ensure(self, mode):
        """Restart only the generation fake when its response mode changes."""
        if self.chat is not None and self.chat.alive() and self.mode == mode:
            return
        self.stop_chat_server()
        self.n += 1
        self.chat = Proc(
            f'chat-server-{self.n}-{mode}',
            [sys.executable, str(TESTS / 'e2e_model_server.py'), str(self.chat_port), mode],
            clean_env(
                LAWBOT_LLM_API_KEY=self.chat_token,
                LAWBOT_PRO_MODEL=self.chat_model,
                LAWBOT_TEST_MODEL_REVISION=STUB_MODEL_REVISION,
                **(
                    {'LAWBOT_TEST_WIRE': str(self.chat_wire), 'LAWBOT_TEST_WIRE_ORDER': str(self.wire_order)}
                    if self.capture_wire
                    else {}
                ),
            ),
            self.tmp,
        )
        self.mode = mode
        self.chat.wait_http(
            self.chat_url + '/v1/models',
            lambda response: (
                response.status_code == 200
                and any(model.get('id') == self.chat_model for model in response.json().get('data', []))
            ),
            headers={'Authorization': f'Bearer {self.chat_token}'},
        )

    def stop_chat_server(self):
        if self.chat is not None:
            self.chat.stop()

    def logs(self):
        return [
            self.request_log,
            *([self.web.log] if self.web else []),
            *([self.ms.log] if self.ms else []),
            *sorted(self.tmp.glob('chat-server-*.log')),
        ]

    def stop(self):
        if self.web is not None:
            self.web.stop()
        self.stop_chat_server()
        if self.ms is not None:
            self.ms.stop()


def request_log(path):
    p = Path(path)
    return [json.loads(line) for line in p.read_text(encoding='utf-8').splitlines()] if p.exists() else []


def wait_request_log(page, path, before):
    """Wait for the server's post-response persistence of exactly one request."""
    deadline = time.monotonic() + 10
    while not (rows := request_log(path)[before:]):
        assert time.monotonic() < deadline, 'Request log was not finalized'
        page.wait_for_timeout(50)
    assert len(rows) == 1
    return rows[0]


def capture_response_body(page, path):
    """Read a clone in the browser before Chromium discards a no-store response."""
    page.evaluate(
        """path => {
            const fetch = window.fetch;
            window.lawbotTestResponse = null;
            window.fetch = async (...args) => {
                const response = await fetch(...args);
                if (new URL(response.url).pathname === path) {
                    window.fetch = fetch;
                    response.clone().text().then(
                        body => { window.lawbotTestResponse = {body}; },
                        error => { window.lawbotTestResponse = {error: String(error)}; },
                    );
                }
                return response;
            };
        }""",
        path,
    )

    def read():
        result = page.wait_for_function('window.lawbotTestResponse', timeout=ANSWER_TIMEOUT).json_value()
        assert 'body' in result, result['error']
        return result['body']

    return read


# ---- UI actions (find elements by role, label and test id) ----
def textbox(page):
    return page.get_by_role('textbox', name='질문')


def login(page, url, user=USER, pw=PW):
    page.goto(url)
    page.get_by_label('사용자명').fill(user)
    page.get_by_label('비밀번호').fill(pw)
    page.get_by_role('button', name='로그인').click()


def ask(page, question):
    textbox(page).fill(question)
    page.get_by_role('button', name='보내기', exact=True).wait_for(state='visible', timeout=ANSWER_TIMEOUT)
    textbox(page).press('Enter')


def answer(page):
    return page.get_by_test_id('answer').last


def answer_body(page):
    return answer(page).get_by_test_id('answer-body')


def stats(page):
    return page.get_by_test_id('lawbot-stats').last


def sources(page):
    """Desktop article panel on the right (the phone sheet has the same test id, so take the first)."""
    return page.get_by_test_id('lawbot-sources').first


def law_cards(page):
    """Text of law article cards in the article panel (decree cards are excluded by their 〔시행령〕/〔시행규칙〕 prefix)."""
    cards = [c.inner_text() for c in sources(page).get_by_test_id('source-card').all()]
    return [c for c in cards if '〔' not in c]


def wait_done(page, timeout=ANSWER_TIMEOUT):
    """A question is finished when '완료' appears in the metrics line (the done stage of fmt_stats)."""
    stats(page).get_by_text('완료').wait_for(timeout=timeout)


# ---- Failure diagnostics ----
def keep_on_failure(request, layer, files, page=None):
    """On failure, copy ``files`` (process output, request log), a screenshot and the HTML to results/<layer>/<time>-<test>/.

    Nothing is kept on success (pytest cleans up tmp).
    """
    rep = getattr(request.node, 'rep_call', None)
    if rep is None or not rep.failed:
        return None
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    out = ROOT / 'results' / layer / f'{stamp}-{request.node.name}'
    out.mkdir(parents=True, exist_ok=True)
    for f in files:
        f = Path(f)
        if f.exists():
            (out / f.name).write_text(f.read_text(encoding='utf-8', errors='replace').replace(PW, '***'))
    if page is not None:
        try:
            page.screenshot(path=str(out / 'screen.png'), full_page=True)
            (out / 'page.html').write_text(page.content(), encoding='utf-8')
        except Exception as e:  # if the page is already closed, files only
            (out / 'screen-error.txt').write_text(repr(e))
    return out


def remove_tree(path):
    shutil.rmtree(path, ignore_errors=True)
