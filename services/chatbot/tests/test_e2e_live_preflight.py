"""Preflight checks and configuration comparison of e2e_live (no model server or browser; runs by default).

Real questions are in test_e2e_live.py (-m e2e_live, after approval).
"""

import datetime

import httpx
import pytest

from fakes import intercept_probes
from test_e2e_live import Live, comparable

ENV = {
    'LAWBOT_MODEL_SERVER': 'http://127.0.0.1:65535',
    'LAWBOT_MODEL_TOKEN': 'test-only-model-token-0123',
    'LAWBOT_LLM_BASE_URL': 'http://127.0.0.1:65534/v1',
    'LAWBOT_LLM_API_KEY': 'test-only-generation-token-0123',
    'LAWBOT_EMB_MODEL': 'emb',
    'LAWBOT_RERANK_MODEL': 'rr',
    'LAWBOT_RERANKER_ENABLED': '1',
    'LAWBOT_PRO_MODEL': 'chat',
    'LAWBOT_MODEL_SERVER_WAIT': '0',
}
NOON = datetime.time(12, 0)


def server(ready=True, missing=(), error=None, chat_revision='sha256:c', concurrent=1, mlx_lm_version='0.31.2'):
    models = [
        {'id': 'emb', 'type': 'embedding', 'loaded': True, 'revision': 'sha256:a'},
        {'id': 'rr', 'type': 'rerank', 'loaded': True, 'revision': 'sha256:b'},
    ]

    def get(self, path, *, generation=False):
        if error:
            raise error
        if generation:
            assert path == '/models'
            return {
                'data': []
                if 'chat' in missing
                else [
                    {
                        'id': 'chat',
                        'object': 'model',
                        'revision': chat_revision,
                        'max_concurrent': concurrent,
                        'mlx_lm_version': mlx_lm_version,
                    }
                ]
            }
        if path == '/health':
            return {'ready': ready, 'commit': 'abc'}
        assert path == '/v1/models'
        return {'data': [model for model in models if model['id'] not in missing]}

    return get


def install_server(env, get):
    env.setattr(Live, 'get', get)

    def handle(request):
        generation = request.headers['Authorization'] == f'Bearer {ENV["LAWBOT_LLM_API_KEY"]}'
        path = request.url.path.removeprefix('/v1') if generation else request.url.path
        return httpx.Response(200, json=get(None, path, generation=generation))

    intercept_probes(env, handle)


@pytest.fixture
def live(tmp_path, env):
    def make(**kw):
        install_server(env, server(**kw))
        return Live(tmp_path, dict(ENV))

    return make


def test_preflight_passes(live):
    assert live().preflight(NOON) == []


@pytest.mark.parametrize('t', [datetime.time(6, 20), datetime.time(6, 30), datetime.time(6, 50)])
def test_preflight_update_window(live, t):
    assert '조문 자동 갱신 시간대' in live().preflight(t)[0]


def test_preflight_no_server_config(tmp_path):
    assert 'LAWBOT_MODEL_SERVER' in Live(tmp_path, {}).preflight(NOON)[0]


def test_preflight_not_ready(live):
    assert 'NotReady' in live(ready=False).preflight(NOON)[0]


def test_preflight_unreachable(live):
    assert 'ConnectError' in live(error=httpx.ConnectError('x')).preflight(NOON)[0]


def test_preflight_marks_and_waits_when_servers_are_down(tmp_path, env):
    marker = tmp_path / 'last-use'
    stack = Live(tmp_path, dict(ENV, LAWBOT_MODEL_USE_FILE=str(marker), LAWBOT_MODEL_SERVER_WAIT='0'))
    requests = []

    async def request(self, method, url, **kwargs):
        assert marker.is_file()
        requests.append(method)
        raise httpx.ConnectError(f'fake down {url}')

    env.setattr(httpx.AsyncClient, 'request', request)
    reasons = stack.preflight(NOON)
    assert requests == ['GET']
    assert 'ConnectError' in reasons[0]
    assert ENV['LAWBOT_MODEL_SERVER'] not in reasons[0]


def test_preflight_missing_model(live):
    assert live(missing=('rr',)).preflight(NOON) == ['모델 없음: rr']


def test_preflight_generation_model_missing(live):
    assert live(missing=('chat',)).preflight(NOON) == ['생성 모델 없음: chat']


def test_preflight_generation_revision_required(live):
    assert live(chat_revision=None).preflight(NOON) == ['생성 모델 revision 없음: chat']


@pytest.mark.parametrize('key', ['LAWBOT_LLM_BASE_URL', 'LAWBOT_LLM_API_KEY'])
def test_preflight_generation_config_required(tmp_path, key):
    config = dict(ENV)
    del config[key]
    assert 'LAWBOT_LLM_BASE_URL·LAWBOT_LLM_API_KEY' in Live(tmp_path, config).preflight(NOON)[0]


def test_config_hides_secrets(live):
    cfg = live().config()
    text = repr(cfg)
    assert ENV['LAWBOT_MODEL_TOKEN'] not in text and 'LAWBOT_MODEL_TOKEN' not in cfg['settings']
    assert ENV['LAWBOT_LLM_API_KEY'] not in text and 'LAWBOT_LLM_API_KEY' not in cfg['settings']
    assert '65535' not in text and '65534' not in text
    assert cfg['model_server_commit'] == 'abc'
    assert [model['revision'] for model in cfg['models']] == ['sha256:a', 'sha256:b']
    assert cfg['generation_models'] == [{'id': 'chat', 'object': 'model', 'revision': 'sha256:c'}]
    assert cfg['generation_server_mlx_lm_version'] == '0.31.2'
    assert 'generation_server_mlx_lm_version_note' not in cfg


def test_comparable_ignores_loaded_but_not_revision(live):
    before = live().config()
    unloaded = before | {'models': [m | {'loaded': False} for m in before['models']]}
    assert comparable(unloaded) == comparable(before)  # production use can change residency
    swapped = before | {'models': [m | {'revision': 'sha256:z'} for m in before['models']]}
    assert comparable(swapped) != comparable(before)  # a different folder under the same id invalidates the run


def test_generation_revision_change_invalidates_run(live):
    before = live(chat_revision='sha256:c').config()
    after = live(chat_revision='sha256:d').config()
    assert comparable(before) != comparable(after)


def test_generation_version_required_and_change_invalidates(live):
    assert 'mlx_lm_version' in live(mlx_lm_version=None).preflight(NOON)[0]
    with pytest.raises(ValueError, match='mlx_lm_version'):
        live(mlx_lm_version=None).config()
    assert comparable(live().config()) != comparable(live(mlx_lm_version='0.32.0').config())


@pytest.mark.parametrize('concurrent', [None, True, '1', 0])
def test_generation_concurrency_required(live, concurrent):
    stack = live(concurrent=concurrent)
    assert 'max_concurrent' in stack.preflight(NOON)[0]
    with pytest.raises(ValueError, match='max_concurrent'):
        stack.config()


def test_generation_concurrency_recorded_and_change_invalidates(live):
    before = live(concurrent=1).config()
    after = live(concurrent=2).config()
    assert before['server_max_concurrent'] == 1
    assert comparable(before) != comparable(after)


def test_external_generation_skips_metadata_probe(tmp_path, env):
    original = server()

    def get(self, path, *, generation=False):
        assert not generation
        return original(self, path)

    install_server(env, get)
    config = ENV | {'LAWBOT_LLM_BASE_URL': 'https://generation.example/v1', 'LAWBOT_LLM_ALLOW_EXTERNAL': '1'}
    stack = Live(tmp_path, config)
    assert stack.preflight(NOON) == []
    assert stack.config()['server_max_concurrent'] is None
