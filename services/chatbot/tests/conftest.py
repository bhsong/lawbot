"""Shared settings for chatbot tests.

Tests run without a real model server, network or passwords: the model server client used by load_app is a
fake by default (fakes.FakeServerClient). Real-model tests live on the model server side
(services/model-server/tests, -m models).
"""

import importlib
import socket
from pathlib import Path

import pytest

from lawbot.paths import DATA

ENV_KEYS = (
    'LAWBOT_USER',
    'LAWBOT_PW',
    'LAWBOT_PROFILE',
    'LAWBOT_EMB_MODEL',
    'LAWBOT_PRO_MODEL',
    'LAWBOT_RERANK_MODEL',
    'LAWBOT_LLM_BASE_URL',
    'LAWBOT_LLM_API_KEY',
    'LAWBOT_LLM_ALLOW_EXTERNAL',
    'LAWBOT_PRO_SYSTEM',
    'LAWBOT_V4_ARTICLES',
    'LAWBOT_RERANKER_ENABLED',
    'LAWBOT_RERANKER_CANDIDATES',
    'LAWBOT_DECREE_ENABLED',
    'LAWBOT_DECREE_TAU',
    'LAWBOT_DECREE_K',
    'LAWBOT_V4_DECREE_ARTICLES',
    'LAWBOT_V5_ARTICLES',
    'LAWBOT_V5_DECREE_ARTICLES',
    'LAWBOT_ENV_FILE',
    'LAWBOT_PORT',
    'LAWBOT_CHAT_CONCURRENCY',
    'LAWBOT_INSTANCE',
    'LAWBOT_MODEL_SERVER',
    'LAWBOT_MODEL_SERVER_PORT',
    'LAWBOT_MODEL_TOKEN',
    'LAWBOT_MODEL_SERVER_WAIT',
    'LAWBOT_MODEL_USE_FILE',
    'LAWBOT_FEEDBACK',
    'LAWBOT_FEEDBACK_DIR',
    'LAWBOT_DB',
    'LAWBOT_CONSULT_TRACE',
    'LAWBOT_CORPUS',
    'LAWBOT_ADMIN_USER',
    'LAWBOT_ADMIN_PW_HASH',
    'LAWBOT_CALENDAR_API_URL',
    'LAWBOT_CALENDAR_ADMIN_TOKEN',
)


LOCAL_MARKERS = ('integration', 'e2e_stub', 'e2e_live')  # tests that connect to the test server on 127.0.0.1
EVAL_FIXTURES = Path(__file__).with_name('fixtures') / 'eval_data'
# modules that read training and evaluation data only through module-level paths under data/
EVAL_DATA_MODULES = (
    'lawbot_tools.eval_v4',
    'lawbot_tools.eval_reasoning',
    'lawbot_tools.eval_m5',
    'lawbot_tools.feedback_review',
    'lawbot.db.dataset_import',
)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    """item.rep_setup, rep_call, rep_teardown: used by e2e fixtures to keep diagnostics only for failed tests."""
    rep = yield
    setattr(item, f'rep_{rep.when}', rep)
    return rep


@pytest.fixture(autouse=True)
def env(request, monkeypatch):
    """Clear the developer shell's auth environment variables and block external network access.

    Integration and e2e tests may connect only to test servers on 127.0.0.1.
    """
    for k in ENV_KEYS:
        monkeypatch.delenv(k, raising=False)
    from lawbot.api_client import REQUEST_ID

    REQUEST_ID.set(None)  # do not carry over a previous test's request id
    monkeypatch.setenv('LAWBOT_EMBED_CACHE', '0')  # do not write to the repo's cache/ (cache tests set it explicitly)
    monkeypatch.setenv('LAWBOT_ENV_FILE', '')  # do not read the developer's .env (envfile tests set it explicitly)
    monkeypatch.setenv(
        'LAWBOT_REQUEST_LOG', ''
    )  # do not write to the repo's logs/requests.jsonl (request log tests set it explicitly)
    if request.node.get_closest_marker('models') is None:
        local_ok = any(request.node.get_closest_marker(m) for m in LOCAL_MARKERS)
        connect, create_connection = socket.socket.connect, socket.create_connection

        def check(address):
            if not (local_ok and isinstance(address, tuple) and address[0] == '127.0.0.1'):
                raise AssertionError(f'테스트 중 외부 네트워크 접속 시도: {address!r}')

        def guarded_connect(sock, address):
            check(address)
            return connect(sock, address)

        def guarded_create_connection(address, *a, **kw):
            check(address)
            return create_connection(address, *a, **kw)

        monkeypatch.setattr(socket.socket, 'connect', guarded_connect)
        monkeypatch.setattr(socket, 'create_connection', guarded_create_connection)
    return monkeypatch


def free_port():
    """Return a currently free 127.0.0.1 port (tests never use fixed port numbers)."""
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def set_auth(env, user='tester', pw='test-only-pw'):  # fake value for tests only
    env.setenv('LAWBOT_USER', user)
    env.setenv('LAWBOT_PW', pw)


ADMIN_USER, ADMIN_PW = 'admin-fixture', 'admin-fixture-only'


@pytest.fixture(scope='session')
def admin_hash():
    import base64
    import hashlib

    salt = bytes(range(16))
    digest = hashlib.scrypt(ADMIN_PW.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    salt64, digest64 = (base64.b64encode(value).decode() for value in (salt, digest))
    return f'scrypt$16384$8$1${salt64}${digest64}'


TEST_TOKEN = 'test-only-model-token-0123'  # fake value for tests only
TEST_LLM_TOKEN = 'test-only-generation-token-0123'


@pytest.fixture(autouse=True)
def model_server(env):
    """Provide separate embedding/rerank and generation client fakes."""
    import lawbot.service as service
    from fakes import FakeOpenAI, FakeServerClient, fake_generation_probe

    env.setenv('LAWBOT_MODEL_SERVER', 'http://127.0.0.1:65535')  # arbitrary boundary value (fake, never connected)
    env.setenv('LAWBOT_MODEL_TOKEN', TEST_TOKEN)
    env.setenv('LAWBOT_LLM_BASE_URL', 'http://127.0.0.1:65534/v1')
    env.setenv('LAWBOT_LLM_API_KEY', TEST_LLM_TOKEN)
    FakeServerClient.reset()
    FakeOpenAI.available = None
    env.setattr(service, 'ModelServerClient', FakeServerClient)
    env.setattr(service, 'OpenAI', FakeOpenAI)
    env.setattr(service, 'probe_generation', fake_generation_probe)
    return FakeServerClient


# ---- Browser E2E (e2e_stub, e2e_live) ----
# the pytest-playwright plugin keeps an event loop open for the whole session, breaking later tests' asyncio.run()
# so each module opens the browser itself and closes it when the module ends
@pytest.fixture(scope='module')
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser):
    """A new browser context with empty cookies for each test."""
    ctx = browser.new_context(locale='ko-KR')
    yield ctx.new_page()
    ctx.close()


@pytest.fixture(autouse=True)
def eval_data(request, monkeypatch):
    """Root of the training and evaluation data this test reads.

    Tests marked `dataset` check the data itself and read data/. Every other test reads the trimmed copy in
    fixtures/eval_data (see its README): each path under data/ held by an evaluation module is pointed at the
    copy when the copy has the same relative path.
    """
    if request.node.get_closest_marker('dataset'):
        return DATA
    for name in EVAL_DATA_MODULES:
        module = importlib.import_module(name)
        for attr, value in list(vars(module).items()):
            if isinstance(value, Path) and value.is_relative_to(DATA):
                copy = EVAL_FIXTURES / value.relative_to(DATA)
                if copy.exists():
                    monkeypatch.setattr(module, attr, copy)
    return EVAL_FIXTURES
