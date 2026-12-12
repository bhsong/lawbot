"""Test model-server requests and dedicated generation API contracts."""

import base64
import json
import os
import types

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from openai import OpenAI

import lawbot.api_client as ac
import lawbot.service as service
from chat_support import run
from conftest import TEST_LLM_TOKEN, TEST_TOKEN
from fakes import intercept_probes
from lawbot.calc_extract import SELECT_MAX_TOKENS
from lawbot_common import readiness
from lawbot_common.llm_endpoint import endpoint
from lawbot_model_server import api as server_api
from lawbot_model_server.config import ModelEntry
from lawbot_model_server.registry import Registry


# ---- Time limit for calls while answering (LAWBOT_MODEL_READ_TIMEOUT) ----
def test_read_timeout_is_model_server_timeout():
    def slow(req):
        raise httpx.ReadTimeout('slow', request=req)

    c = mock_client(slow)
    with pytest.raises(ac.ModelServerTimeout, match='300초'):
        c.embed('emb', ['q'], 'query', timeout=ac.request_timeout(300))
    with pytest.raises(ac.ModelServerTimeout):
        c.rerank('rr', 'q', ['d'], timeout=ac.request_timeout(300))


def test_connect_timeout_stays_connection_error():
    def down(req):
        raise httpx.ConnectTimeout('down', request=req)

    with pytest.raises(ConnectionError, match='연결할 수 없습니다'):
        mock_client(down).embed('emb', ['q'], 'query', timeout=ac.request_timeout(300))


def test_timeout_only_on_question_calls():
    # encoding the article index at startup is slow and unlimited; only query embedding and rerank are limited
    seen = []

    def handler(req):
        seen.append((req.url.path, req.extensions['timeout']))
        if req.url.path == '/v1/rerank':
            return httpx.Response(200, json={'results': [{'index': 0, 'relevance_score': 0.5}]})
        vec = base64.b64encode(np.zeros(4, '<f4').tobytes()).decode()
        return httpx.Response(200, json={'data': [{'index': 0, 'embedding': vec}]})

    c = mock_client(handler)
    emb = ac.Embedder(c, 'emb', query_timeout=ac.request_timeout(120))
    emb.encode(['조문'], 'document')
    emb.encode(['질문'], 'query')
    from lawbot.reranker import Reranker

    Reranker(c, 'rr', timeout=ac.request_timeout(120)).score('질문', ['조문'])
    (_, doc), (_, query), (_, rr) = seen
    assert doc['read'] is None and query['read'] == rr['read'] == 120 and query['connect'] == 5


def test_read_timeout_setting(env):
    assert service.read_timeout() == 300  # default
    env.setenv('LAWBOT_MODEL_READ_TIMEOUT', '60')
    assert service.read_timeout() == 60
    for bad in ('0', '-1', 'x'):
        env.setenv('LAWBOT_MODEL_READ_TIMEOUT', bad)
        with pytest.raises(ValueError, match='LAWBOT_MODEL_READ_TIMEOUT'):
            service.read_timeout()


def test_load_app_applies_read_timeout(env):
    from fakes import FakeLLM, FakeRetriever

    env.setattr(service, 'Retriever', FakeRetriever)
    env.setattr(service, 'LLM', FakeLLM)
    env.setenv('LAWBOT_MODEL_READ_TIMEOUT', '90')
    a = service.load_app()
    assert a.retriever.args[0][0].query_timeout.read == 90  # query embedding
    oa = a.llm.client  # generation (openai SDK)
    assert oa.kw['timeout'].read == 90 and oa.kw['timeout'].connect == 5


# ---- api_client (httpx MockTransport) ----
def mock_client(handler):
    return ac.ModelServerClient(
        'http://127.0.0.1:9',
        TEST_TOKEN,
        http=httpx.Client(base_url='http://127.0.0.1:9', transport=httpx.MockTransport(handler)),
    )


def test_embed_base64_exact_and_request_fields():
    want = np.array([[0.1, 1 / 3, -2.5], [1e-8, 0.0, 7.25]], dtype=np.float32)
    seen = {}

    def handler(req):
        seen['auth'], seen['body'] = req.headers['authorization'], req.read()
        data = [
            {'index': i, 'embedding': base64.b64encode(row.astype('<f4').tobytes()).decode()}
            for i, row in enumerate(want)
        ]
        return httpx.Response(200, json={'data': data[::-1]})  # matched by index even when returned out of order

    got = mock_client(handler).embed('emb', ['가', '나'], 'query', 2304)
    assert got.dtype == np.float32 and np.array_equal(got, want)
    assert seen['auth'] == f'Bearer {TEST_TOKEN}'
    import json

    assert json.loads(seen['body']) == {
        'model': 'emb',
        'input': ['가', '나'],
        'encoding_format': 'base64',
        'input_type': 'query',
        'max_seq_length': 2304,
    }


def test_rerank_maps_scores_to_input_order():
    def handler(req):
        return httpx.Response(
            200,
            json={
                'results': [
                    {'index': 2, 'relevance_score': 0.9},
                    {'index': 0, 'relevance_score': 0.5},
                    {'index': 1, 'relevance_score': 0.1},
                ]
            },
        )

    assert mock_client(handler).rerank('rr', 'q', ['a', 'b', 'c'], 'TASK') == [0.5, 0.1, 0.9]


@pytest.mark.parametrize('indices', [[0, -1], [0, 2], [0, 0], [0], [0, 1, 1]])
@pytest.mark.parametrize('endpoint', ['embed', 'rerank'])
def test_model_response_indices_must_match_inputs(endpoint, indices):
    vector = base64.b64encode(np.zeros(4, '<f4').tobytes()).decode()
    body = (
        {'data': [{'index': i, 'embedding': vector} for i in indices]}
        if endpoint == 'embed'
        else {'results': [{'index': i, 'relevance_score': 0.5} for i in indices]}
    )
    client = mock_client(lambda _: httpx.Response(200, json=body))
    with pytest.raises(ac.ModelServerError):
        if endpoint == 'embed':
            client.embed('emb', ['a', 'b'])
        else:
            client.rerank('rr', 'q', ['a', 'b'])


def test_request_bodies_pass_server_validation():
    # the contract models the model server uses (lawbot_common.api) accept the request bodies the web app builds as is
    from lawbot_common import api as contract

    bodies = []

    def handler(req):
        bodies.append((req.url.path, req.read()))
        if req.url.path == contract.RERANK_PATH:
            return httpx.Response(200, json={'results': [{'index': 0, 'relevance_score': 0.5}]})
        vec = base64.b64encode(np.zeros(2, '<f4').tobytes()).decode()
        return httpx.Response(200, json={'data': [{'index': 0, 'embedding': vec}]})

    c = mock_client(handler)
    c.embed('emb', ['가'], 'query', 2304)
    c.embed('emb', ['가'])
    c.rerank('rr', 'q', ['a'], 'TASK')
    c.rerank('rr', 'q', ['a'])
    models = {contract.EMBEDDINGS_PATH: contract.EmbeddingRequest, contract.RERANK_PATH: contract.RerankRequest}
    for path, body in bodies:
        models[path].model_validate_json(body)  # unknown fields or wrong types raise ValidationError


@pytest.mark.parametrize(
    'path,body',
    [
        ('/v1/models', {'object': 'list'}),  # no data
        ('/v1/models', {'data': [{'id': 'x', 'type': 'llm', 'loaded': True}]}),  # unknown type
        ('/v1/embeddings', {'data': [{'embedding': 'AAAA'}]}),  # no index
        ('/v1/rerank', {'results': [{'index': 0}]}),  # no score
        ('/health', {}),
    ],
)
def test_malformed_server_response_is_model_server_error(path, body):
    c = mock_client(lambda req: httpx.Response(200, json=body))
    call = {
        '/v1/models': c.models,
        '/v1/embeddings': lambda: c.embed('emb', ['가']),
        '/v1/rerank': lambda: c.rerank('rr', 'q', ['a']),
        '/health': c.ready,
    }[path]
    with pytest.raises(ac.ModelServerError, match='응답 형식'):
        call()


@pytest.mark.parametrize(
    'status,body,exc,match',
    [
        (401, {'error': {'message': 'x', 'type': 'authentication_error'}}, ac.ModelServerError, 'LAWBOT_MODEL_TOKEN'),
        (503, {'error': {'message': '불러오는 중', 'type': 'server_not_ready'}}, ac.ModelServerError, '불러오는 중'),
        (
            500,
            {'error': {'message': '폴더 없음', 'type': 'server_error', 'code': 'FileNotFoundError'}},
            ac.ModelServerError,
            '폴더 없음',
        ),
        (502, None, ac.ModelServerError, '502'),
    ],
)
def test_errors(status, body, exc, match):
    def handler(req):
        return httpx.Response(status, json=body) if body else httpx.Response(status, text='bad gateway')

    with pytest.raises(exc, match=match) as e:
        mock_client(handler).models()
    if exc is ac.ModelServerError:
        assert e.value.status == status
    assert TEST_TOKEN not in str(e.value)


def test_connection_error_is_connection_error():
    def handler(req):
        raise httpx.ConnectError('refused')

    with pytest.raises(ConnectionError, match='모델 서버에 연결할 수 없습니다'):
        mock_client(handler).ready()


def test_proxy_env_is_ignored(env):
    # even with proxy environment variables set, connect directly to the 127.0.0.1 model server (questions never go through a proxy)
    env.setenv('HTTP_PROXY', 'http://10.255.255.1:3128')
    env.setenv('ALL_PROXY', 'http://10.255.255.1:3128')
    c = ac.ModelServerClient('http://127.0.0.1:9', TEST_TOKEN)
    assert c.http._trust_env is False
    assert c.http.timeout.connect == 5.0 and c.http.timeout.read is None


def test_wait_ready(env):
    env.setattr(readiness, 'WAIT_INTERVAL', 0.01)
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if len(seen) == 1:
            raise httpx.ConnectError('synthetic connection failure', request=request)
        return httpx.Response(200, json={'ready': len(seen) >= 3})

    intercept_probes(env, handler)
    client = ac.ModelServerClient('http://127.0.0.1:9', TEST_TOKEN)
    ac.wait_ready(client, 5)
    assert seen == ['/health'] * 3

    intercept_probes(env, lambda _: httpx.Response(200, json={'ready': False}))
    with pytest.raises(readiness.ReadinessTimeout, match='LAWBOT_MODEL_SERVER_WAIT'):
        ac.wait_ready(client, 0.05)


@pytest.fixture
def generation_startup(env):
    from fakes import FakeRetriever
    from lawbot import deploy

    state = types.SimpleNamespace(now=0.0, ready_at=0.0, requests=[], sleeps=[], failures=[], models=None)
    state.models = [{'id': deploy.get_profile().model.model, 'object': 'model', 'mlx_lm_version': '0.31.2'}]

    async def sleep(seconds):
        state.sleeps.append(seconds)
        state.now += seconds

    def handler(request):
        if request.url.path == '/health':
            return httpx.Response(200, json={'ready': state.now >= state.ready_at})
        assert request.url.path == '/v1/models'
        state.requests.append((state.now, request.extensions['timeout']))
        failure = state.failures.pop(0) if state.failures else None
        if failure == 'refused':
            raise httpx.ConnectError('Connection refused', request=request)
        if failure == 'timeout':
            state.now += request.extensions['timeout']['read']
            raise httpx.ReadTimeout('Loading', request=request)
        if failure:
            return httpx.Response(
                failure,
                json={'error': {'type': 'server_not_ready', 'message': 'Loading', 'code': 'server_not_ready'}},
            )
        return httpx.Response(200, json={'object': 'list', 'data': state.models})

    async def probe_generation(budget, url, token):
        return await budget.models(f'{url}/models', token, '생성 서버')

    async def probe_ready(self, budget):
        await budget.get(f'{self.url}/health', self.token, '모델 서버', ready=lambda data: data['ready'])

    intercept_probes(env, handler)
    env.setattr(service, 'probe_generation', probe_generation)
    env.setattr(service.ModelServerClient, 'probe_ready', probe_ready)
    env.setattr(service, 'Retriever', FakeRetriever)
    env.setattr(readiness, 'monotonic', lambda: state.now)
    env.setattr(readiness, 'sleep', sleep)
    env.setenv('LAWBOT_MODEL_SERVER_WAIT', '2.5')
    yield state


@pytest.mark.parametrize('failure', [503, 'refused'])
def test_load_app_waits_for_generation_ready(generation_startup, failure):
    state = generation_startup
    state.failures = [failure, failure]
    app = service.load_app()
    assert app.llm_mode == 'api'
    assert [when for when, _ in state.requests] == [0, 1, 2]
    assert state.sleeps == [1, 1]
    assert [timeout['read'] for _, timeout in state.requests] == [2.5, 1.5, 0.5]
    assert [timeout['connect'] for _, timeout in state.requests] == [2.5, 1.5, 0.5]


@pytest.mark.parametrize('failure', [401, 'missing', 500])
def test_load_app_generation_fails_without_retry(generation_startup, failure):
    state = generation_startup
    if failure in (401, 500):
        state.failures = [failure]
        error, message = ac.ModelServerError, rf'생성 서버: HTTPStatusError \(HTTP {failure}\)'
    else:
        state.models = []
        error, message = RuntimeError, 'chat '
    with pytest.raises(error, match=message):
        service.load_app()
    assert len(state.requests) == 1
    assert state.sleeps == []


@pytest.mark.parametrize('ready', [True, False])
def test_generation_zero_wait_checks_once(generation_startup, env, ready):
    state = generation_startup
    state.failures = [] if ready else [503]
    env.setenv('LAWBOT_MODEL_SERVER_WAIT', '0')
    if ready:
        assert service.load_app().llm_mode == 'api'
    else:
        with pytest.raises(RuntimeError, match='LAWBOT_MODEL_SERVER_WAIT'):
            service.load_app()
    assert len(state.requests) == 1
    assert state.sleeps == []


@pytest.mark.parametrize('failure', [503, 'refused'])
def test_load_app_generation_wait_expires(generation_startup, failure):
    state = generation_startup
    state.failures = [failure] * 10
    with pytest.raises(RuntimeError, match=r'생성 서버.*2.5초.*LAWBOT_MODEL_SERVER_WAIT'):
        service.load_app()
    assert state.now == 2.5
    assert [when for when, _ in state.requests] == [0, 1, 2]
    assert state.sleeps == [1, 1, 0.5]


def test_load_app_generation_probe_respects_remaining_budget(generation_startup):
    state = generation_startup
    state.failures = ['timeout']
    with pytest.raises(RuntimeError, match=r'생성 서버.*2.5초.*LAWBOT_MODEL_SERVER_WAIT'):
        service.load_app()
    assert state.now == 2.5
    assert len(state.requests) == 1
    assert state.sleeps == []


def test_load_app_shares_readiness_deadline_between_servers(generation_startup):
    state = generation_startup
    state.ready_at = 2
    state.failures = ['timeout']
    with pytest.raises(ac.ModelServerError, match='생성 서버'):
        service.load_app()
    assert state.now == 2.5
    assert [(when, timeout['read']) for when, timeout in state.requests] == [(2, 0.5)]


# ---- Generation API address ----


@pytest.mark.parametrize('value', [None, '', '   '])
def test_llm_endpoint_requires_explicit_url(env, value):
    if value is None:
        env.delenv('LAWBOT_LLM_BASE_URL', raising=False)
    else:
        env.setenv('LAWBOT_LLM_BASE_URL', value)
    with pytest.raises(RuntimeError, match='LAWBOT_LLM_BASE_URL'):
        endpoint()


@pytest.mark.parametrize('key', [None, '', '   ', 'short-secret'])
def test_llm_endpoint_requires_dedicated_key(env, key):
    env.setenv('LAWBOT_LLM_BASE_URL', 'http://127.0.0.1:65534/v1')
    if key is None:
        env.delenv('LAWBOT_LLM_API_KEY', raising=False)
    else:
        env.setenv('LAWBOT_LLM_API_KEY', key)
    with pytest.raises(RuntimeError, match='LAWBOT_LLM_API_KEY') as exc:
        endpoint()
    assert TEST_TOKEN not in str(exc.value)
    if key and key.strip():
        assert key not in str(exc.value)


def test_missing_models_uses_separate_generation_ids(env):
    from lawbot import deploy

    p = deploy.get_profile()
    available = [{'id': p.emb_model, 'type': 'embedding'}]
    chat = [{'id': p.model.model, 'object': 'model', 'revision': 'chat-revision', 'mlx_lm_version': '0.31.2'}]
    assert service.missing_models(available, p, None, chat_available=chat) == []
    assert service.missing_models(available + chat, p, None, chat_available=[]) == [('chat', p.model.model)]


def test_llm_endpoint_external_needs_opt_in(env):
    env.setenv('LAWBOT_LLM_BASE_URL', 'https://api.example.com/v1')
    with pytest.raises(ValueError, match='LAWBOT_LLM_ALLOW_EXTERNAL=1'):
        endpoint()
    env.setenv('LAWBOT_LLM_ALLOW_EXTERNAL', '1')
    env.delenv('LAWBOT_LLM_API_KEY')
    with pytest.raises(RuntimeError, match='LAWBOT_LLM_API_KEY'):
        endpoint()
    env.setenv('LAWBOT_LLM_API_KEY', TEST_LLM_TOKEN)
    assert endpoint() == ('https://api.example.com/v1', TEST_LLM_TOKEN, True)
    env.setenv('LAWBOT_LLM_BASE_URL', 'http://api.example.com/v1')
    with pytest.raises(ValueError, match='https만'):
        endpoint()


def test_llm_endpoint_other_local_port(env):
    env.setenv('LAWBOT_LLM_BASE_URL', 'http://127.0.0.1:65534/v1/')
    assert endpoint() == ('http://127.0.0.1:65534/v1', TEST_LLM_TOKEN, False)
    env.setenv('LAWBOT_LLM_BASE_URL', 'https://127.0.0.1/v1')
    with pytest.raises(ValueError, match=r'http://127\.0\.0\.1:<포트>/v1'):
        endpoint()
    env.setenv('LAWBOT_LLM_BASE_URL', 'https://user:pw@api.example.com/v1')
    with pytest.raises(ValueError, match='형식 오류'):
        endpoint()


def test_load_app_requires_model_server(env):
    env.delenv('LAWBOT_MODEL_SERVER')
    with pytest.raises(RuntimeError, match='LAWBOT_MODEL_SERVER'):
        service.load_app()


def test_external_llm_skips_server_chat_models(env, model_server):
    from fakes import FakeLLM, FakeRetriever

    env.setattr(service, 'Retriever', FakeRetriever)
    env.setattr(service, 'LLM', FakeLLM)
    env.setenv('LAWBOT_LLM_BASE_URL', 'https://api.example.com/v1')
    env.setenv('LAWBOT_LLM_ALLOW_EXTERNAL', '1')
    env.setenv('LAWBOT_LLM_API_KEY', TEST_LLM_TOKEN)

    def unexpected_discovery(client):
        raise AssertionError('External APIs must not be queried for chat models')

    env.setattr(service, 'generation_models', unexpected_discovery)
    env.setenv('LAWBOT_PRO_MODEL', 'gpt-cloud')
    model_server.available = [{'id': 'lawbot-emb-v4', 'type': 'embedding'}]  # the server serves embeddings only
    a = service.load_app()
    assert a.llm_mode == 'external'
    llm = a.llm
    assert llm.path == 'gpt-cloud' and llm.client.kw['base_url'] == 'https://api.example.com/v1'
    assert llm.client.kw['api_key'] == TEST_LLM_TOKEN and llm.client.kw['http_client']._trust_env is True


@pytest.mark.parametrize('call', ['stream', 'router'])
@pytest.mark.parametrize(
    'status,kind,expected',
    [
        (503, 'server_busy', 'model_server_busy'),
        (503, 'server_not_ready', 'model_server'),
        (500, 'server_busy', 'generation'),
    ],
)
def test_generation_http_busy_classification(call, status, kind, expected):
    from lawbot.llm import LLM

    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            status, json={'error': {'type': kind, 'code': 'queue_full', 'message': 'Synthetic queue full'}}
        )

    with OpenAI(
        base_url='http://127.0.0.1:9/v1',
        api_key=TEST_LLM_TOKEN,
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handle)),
    ) as client:
        llm = LLM('synthetic', client, 'system')
        with pytest.raises(ac.ModelServerError) as error:
            if call == 'stream':
                list(llm.stream('question', []))
            else:
                llm.route_calculation('question')
    assert service.error_type(error.value, 'generation') == expected
    assert (error.value.status, error.value.kind, error.value.code) == (status, kind, 'queue_full')
    assert len(requests) == 1


# Separate generation HTTP fake and the real embedding/rerank app with fake models.


class Chat:
    def __init__(self, path):
        self.calls = []

    def stream(self, messages, **kw):
        self.calls.append((messages, kw))
        first_hit = messages[1]['content'].splitlines()[1].removeprefix('[1] ')
        text = f'【결론】\n예고해야 합니다.\n\n【근거 조문】\n{first_hit}'
        for i, c in enumerate((text[:8], text[8:])):
            yield types.SimpleNamespace(
                text=c,
                prompt_tokens=50,
                generation_tokens=i + 1,
                prompt_tps=500.0,
                generation_tps=25.0,
                finish_reason='stop' if i else None,
            )


class Emb:
    def __init__(self, path):
        self.calls = []

    def encode(self, texts, input_type='document', max_seq_length=None):
        self.calls.append((len(texts), input_type, max_seq_length))
        v = np.zeros((len(texts), 64), np.float32)
        for i, t in enumerate(texts):
            for ch in t:
                v[i, ord(ch) % 64] += 1 / 3
        return v


class Rr:
    def __init__(self, path):
        self.calls = []

    def score(self, query, docs, instruction=None):
        self.calls.append(instruction)
        return [1 / (1 + len(d)) for d in docs]


@pytest.fixture
def real_server(env):
    """Exercise independent authenticated generation and embedding/rerank HTTP boundaries."""
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, StreamingResponse

    entries = [
        ModelEntry('lawbot-emb-v4', 'embedding', None),
        ModelEntry('qwen3-reranker-4b', 'rerank', None),
    ]
    reg = Registry(entries, {'embedding': Emb, 'rerank': Rr})
    reg.load_fixed()
    reg.chat = {'qwen3.8-27b-4bit': Chat(None)}
    reg.generation_requests = []
    generation = FastAPI()

    @generation.middleware('http')
    async def authenticate(request, call_next):
        if request.headers.get('authorization') != f'Bearer {TEST_LLM_TOKEN}':
            return JSONResponse(
                {'error': {'message': 'Unauthorized', 'type': 'authentication_error', 'code': 'invalid_api_key'}},
                status_code=401,
            )
        reg.generation_requests.append((request.url.path, request.headers.get('x-request-id')))
        return await call_next(request)

    @generation.get('/v1/models')
    async def models():
        return {
            'object': 'list',
            'data': [
                {'id': model, 'object': 'model', 'revision': 'synthetic-e2e', 'mlx_lm_version': '0.31.2'}
                for model in reg.chat
            ],
        }

    @generation.post('/v1/chat/completions')
    async def completions(request: Request):
        body = await request.json()
        model = body['model']
        if model not in reg.chat:
            return JSONResponse(
                {'error': {'message': 'Unknown model', 'type': 'invalid_request_error', 'code': 'model_not_found'}},
                status_code=404,
            )
        options = {
            'max_tokens': body.get('max_tokens', 1024),
            'temperature': body.get('temperature', 0),
            'top_p': body.get('top_p'),
            'enable_thinking': body.get('chat_template_kwargs', {}).get('enable_thinking', True),
        }
        base = {'id': 'chatcmpl-test', 'created': 1, 'model': model}

        def usage(item):
            prompt, completion = getattr(item, 'prompt_tokens', 0), getattr(item, 'generation_tokens', 0)
            return {'prompt_tokens': prompt, 'completion_tokens': completion, 'total_tokens': prompt + completion}

        def chunk(delta, finish=None, **extra):
            return (
                base
                | {
                    'object': 'chat.completion.chunk',
                    'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
                }
                | extra
            )

        def events():
            last = types.SimpleNamespace()
            try:
                yield 'data: ' + json.dumps(chunk({'reasoning': 'private synthetic reasoning'})) + '\n\n'
                for item in reg.chat[model].stream(body['messages'], **options):
                    last = item
                    yield 'data: ' + json.dumps(chunk({'content': item.text})) + '\n\n'
                timings = {key: getattr(last, key, None) for key in ('prompt_tps', 'generation_tps')}
                yield 'data: ' + json.dumps(chunk({}, 'stop', usage=usage(last), timings=timings)) + '\n\n'
                yield 'data: [DONE]\n\n'
            except Exception as error:
                yield (
                    'data: '
                    + json.dumps(
                        {'error': {'message': str(error), 'type': 'server_error', 'code': type(error).__name__}}
                    )
                    + '\n\n'
                )

        if body.get('stream'):
            return StreamingResponse(events(), media_type='text/event-stream')
        items = list(reg.chat[model].stream(body['messages'], **options))
        return base | {
            'object': 'chat.completion',
            'choices': [
                {
                    'index': 0,
                    'message': {'role': 'assistant', 'content': ''.join(item.text for item in items)},
                    'finish_reason': 'stop',
                }
            ],
            'usage': usage(items[-1]) if items else usage(types.SimpleNamespace()),
        }

    tc = TestClient(server_api.create_app(TEST_TOKEN, reg))
    generation_client = TestClient(generation)
    real_client = ac.ModelServerClient
    env.setattr(service, 'ModelServerClient', lambda url, token: real_client(url, token, http=tc))
    env.setattr(service, 'OpenAI', lambda **kw: OpenAI(**(kw | {'http_client': generation_client})))
    model_probe = httpx.ASGITransport(app=tc.app)
    generation_probe = httpx.ASGITransport(app=generation)

    async def request(client, method, url, *, headers, timeout, **kwargs):
        transport = generation_probe if str(url).startswith(os.environ['LAWBOT_LLM_BASE_URL']) else model_probe
        response = await transport.handle_async_request(
            client.build_request(method, url, headers=headers, timeout=timeout)
        )
        await response.aread()
        return response

    async def probe_generation(budget, url, token):
        return await budget.models(f'{url}/models', token, '생성 서버')

    env.setattr(httpx.AsyncClient, 'request', request)
    env.setattr(service, 'probe_generation', probe_generation)
    with tc, generation_client:
        yield reg


def test_end_to_end_through_real_server_app(env, real_server, tmp_path):
    env.setenv('LAWBOT_REQUEST_LOG', str(tmp_path / 'requests.jsonl'))
    a = service.load_app()  # build the 415-article index from server embeddings
    emb = real_server.fixed['lawbot-emb-v4']
    assert emb.calls == [(415, 'document', 2304)]
    assert len(a.retriever.ids) == 415 and a.retriever.D.shape == (415, 64)
    steps = list(service.ask(a, '수습 기간에도 해고 예고를 해야 하나요?'))
    assert steps[0][0] == 'generate' and steps[-1][0] == 'done'
    _, hits, raw, st = steps[-1]
    assert raw == f'【결론】\n예고해야 합니다.\n\n【근거 조문】\n{hits[0]["doc"].splitlines()[0]}'
    assert (st['prompt_tokens'], st['gen_tokens'], st['tps'], st['peak_gb'], st['finish']) == (
        50,
        2,
        25.0,
        None,
        'stop',
    )
    assert emb.calls[-1] == (1, 'query', 2304)
    messages, kw = real_server.chat[a.profile.model.model].calls[0]
    assert messages[1]['content'].startswith('[참고 조문]\n[1] ') and messages[1]['content'].endswith(
        '[질문]\n수습 기간에도 해고 예고를 해야 하나요?'
    )
    assert kw == {'max_tokens': 1024, 'temperature': 0.0, 'top_p': None, 'enable_thinking': True}
    r = run(a, '해고 예고?')
    text, stats = r.text, r.stats
    assert text.startswith('예고해야 합니다.') and '25.0 tok/s' in stats


@pytest.mark.parametrize(
    ('answer', 'check'),
    [
        ('【결론】 세액공제액은 225,000원입니다.', 'mismatch'),
        ('【결론】 계산표를 확인해 주세요.', 'missing'),
        ('【결론】 실손보험금 100만 원 차감 후 의료비 200만 원 기준 세액공제액은 75,000원입니다.', 'match'),
    ],
)
def test_calculation_router_through_real_server_app(env, real_server, tmp_path, capsys, answer, check):
    from lawbot import web
    from lawbot.calculators import MEDICAL

    question = '2026년 총급여 5천만 원, 의료비 300만 원, 실손보험금 100만 원입니다. 의료비 세액공제액은 얼마인가요?'
    path = tmp_path / 'requests.jsonl'
    env.setenv('LAWBOT_REQUEST_LOG', str(path))
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')

    def stream(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if kwargs['max_tokens'] == SELECT_MAX_TOKENS:
            text = MEDICAL
        elif '계산 입력 분류기' in messages[0]['content']:
            text = '1=x\n2=gross_pay\n3=medical_expenses\n4=insurance_reimbursement'
        else:
            first_hit = messages[1]['content'].splitlines()[1].removeprefix('[1] ').split('(', 1)[0]
            text = answer + f'\n\n【근거 조문】\n{first_hit}'
        yield types.SimpleNamespace(text=text, finish_reason='stop')

    env.setattr(Chat, 'stream', stream)
    app = service.load_app()
    app.settings = None
    app.calculator_dependencies = {MEDICAL: ()}

    capsys.readouterr()
    events = list(web.chat_events(app, question))
    event_names = [event for event, _ in events]
    assert event_names.index('calculation') < event_names.index('calculation_check') < event_names.index('done')
    assert 'answer' not in event_names
    done = dict(events)['done']
    if check == 'match':
        assert '75,000원' in done['text'] and 'notice' not in done
    else:
        assert done['text'] == '' and '계산' in done['notice']
    assert dict(events)['calculation']['results'][0]['value'] == 75_000
    assert dict(events)['calculation_check'] == {'status': check}
    record = json.loads(path.read_text(encoding='utf-8'))
    assert record['calculator'] == MEDICAL
    assert record['calculation_status'] == 'calculated'
    assert record['router_reason'] == 'selected' and record['router_ms'] >= 0
    assert record['calculation_check'] == check
    assert record['answer_verdict'] == ('shown' if check == 'match' else f'calculation_{check}')
    assert record['call_counts'] == {'router': 1, 'embedding': 1, 'search': 1, 'rerank': 1, 'llm': 1}
    assert not any(value in path.read_text(encoding='utf-8') for value in ('5천만', '75,000', '75000', question))
    chat = real_server.chat[app.profile.model.model]
    (router_messages, router_kwargs), (label_messages, label_kwargs), (answer_messages, answer_kwargs) = chat.calls
    assert router_messages[1]['content'] == question
    assert label_messages[1]['content'].startswith('[1:2026년] 총급여 [2:5천만 원]')
    assert router_kwargs == {
        'max_tokens': SELECT_MAX_TOKENS,
        'temperature': 0.0,
        'top_p': None,
        'enable_thinking': False,
    }
    assert label_kwargs['max_tokens'] == 112 and label_kwargs['temperature'] == 0.0
    assert answer_kwargs['max_tokens'] == 1024
    assert answer_messages[1]['content'].startswith('[참고 조문]\n')
    assert f'[질문]\n{question}\n\n[계산 결과]\n' in answer_messages[1]['content']
    assert '계산 결과의 숫자를 그대로 쓰고 다시 계산하지 말 것.' in answer_messages[1]['content']
    posts = [line for line in capsys.readouterr().out.splitlines() if ' POST ' in line]
    assert len(posts) == 2
    assert [path for path, _ in real_server.generation_requests].count('/v1/chat/completions') == 3


def test_web_noncalculation_prompt_and_calls_unchanged(env, real_server, capsys):
    from fakes import HITS
    from lawbot import web

    search = service.Retriever.search

    def search_with_fixed_hits(self, query, k=3):
        search(self, query, k)
        return HITS[:k]

    env.setattr(service.Retriever, 'search', search_with_fixed_hits)
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    app = service.load_app()
    capsys.readouterr()
    events = list(web.chat_events(app, '해고 예고?'))
    assert all(event not in {'calculation', 'calculation_check'} for event, _ in events)
    calls = real_server.chat[app.profile.model.model].calls
    assert len(calls) == 1
    messages, kwargs = calls[0]
    assert messages[0]['content'].encode() == service.system_text(app.profile).encode()
    assert (
        messages[1]['content'].encode()
        == (
            '[참고 조문]\n[1] 근로기준법 제26조(해고의 예고)\n'
            '사용자는 근로자를 해고하려면 적어도 30일 전에 예고를 하여야 한다.\n\n'
            '[2] 근로기준법 제36조(금품 청산)\n'
            '사용자는 근로자가 사망 또는 퇴직한 경우에는 14일 이내에 지급하여야 한다.\n\n[질문]\n해고 예고?'
        ).encode()
    )
    assert kwargs == {'max_tokens': 1024, 'temperature': 0.0, 'top_p': None, 'enable_thinking': True}
    posts = [line.split()[2] for line in capsys.readouterr().out.splitlines() if ' POST ' in line]
    assert posts == ['/v1/embeddings', '/v1/rerank']
    assert [path for path, _ in real_server.generation_requests].count('/v1/chat/completions') == 1


def test_gated_lookup_uses_identical_rag_messages_and_no_calculation_event(env, real_server, tmp_path, capsys):
    from lawbot import web
    from lawbot.calc_gate import is_calculation_question

    question = '2026년 근로소득자의 표준세액공제 법정 금액은 얼마인가요?'
    assert is_calculation_question(question)
    original_stream = Chat.stream

    def stream(self, messages, **kwargs):
        if kwargs['max_tokens'] == SELECT_MAX_TOKENS:
            self.calls.append((messages, kwargs))
            yield types.SimpleNamespace(text='lookup', finish_reason='stop')
        else:
            yield from original_stream(self, messages, **kwargs)

    env.setattr(Chat, 'stream', stream)
    path = tmp_path / 'requests.jsonl'
    env.setenv('LAWBOT_REQUEST_LOG', str(path))
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    app = service.load_app()
    list(service.ask(app, question))
    chat = real_server.chat[app.profile.model.model]
    [(baseline, baseline_kwargs)] = chat.calls

    capsys.readouterr()
    events = list(web.chat_events(app, question))
    assert 'done' in dict(events)
    assert all(event not in {'calculation', 'calculation_check'} for event, _ in events)
    _, (router, router_kwargs), (answer, answer_kwargs) = chat.calls
    assert router[1]['content'] == question and router_kwargs['max_tokens'] == SELECT_MAX_TOKENS
    assert [message['content'].encode() for message in answer] == [message['content'].encode() for message in baseline]
    assert answer_kwargs == baseline_kwargs
    posts = [line.split()[2] for line in capsys.readouterr().out.splitlines() if ' POST ' in line]
    assert posts == ['/v1/embeddings', '/v1/rerank']
    assert [path for path, _ in real_server.generation_requests][-2:] == ['/v1/chat/completions'] * 2
    row = json.loads(path.read_text(encoding='utf-8').splitlines()[-1])
    assert row['router_reason'] == 'lookup_question' and row['calculation_status'] == 'none'


def test_router_unavailable_shows_temporary_guidance_and_continues_rag(env, real_server, tmp_path):
    from lawbot import web

    question = '2026년 총급여 5천만 원, 의료비 300만 원이면 세액공제액은 얼마인가요?'
    diagnostic = 'fixture private transport diagnostic'
    router_tokens = []

    def unavailable(self, system, user, max_tokens, metrics, purpose):
        router_tokens.append((max_tokens, purpose))
        raise ac.ModelServerError(diagnostic, 503)

    env.setattr(service.LLM, '_router_completion', unavailable)
    path = tmp_path / 'requests.jsonl'
    env.setenv('LAWBOT_REQUEST_LOG', str(path))
    app = service.load_app()
    events = dict(web.chat_events(app, question))

    assert events['calculation']['status'] == 'none'
    assert events['calculation']['message'].startswith('계산 판정을 일시적으로 하지 못했습니다.')
    assert diagnostic not in events['calculation']['message']
    assert events['done']['text'].startswith('예고해야 합니다.')
    assert 'error' not in events
    assert router_tokens == [(SELECT_MAX_TOKENS, 'router_select')]
    [(messages, _)] = real_server.chat[app.profile.model.model].calls
    assert messages[1]['content'].startswith('[참고 조문]\n')
    assert '직접 계산하지 말고 계산에 필요한 정보와 근거 조문만 안내할 것.' in messages[1]['content']
    logged = path.read_text(encoding='utf-8')
    record = json.loads(logged)
    assert record['router_reason'] == 'model_error'
    assert record['calculation_status'] == 'none'
    assert diagnostic not in logged and question not in logged


def test_request_id_reaches_model_server_log(env, real_server, capsys):
    # the embedding, rerank and generation requests of one question send the same X-Request-Id, which appears in the model server access log (without question text)

    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    a = service.load_app()
    capsys.readouterr()
    real_server.generation_requests.clear()
    steps = list(service.ask(a, '수습 기간에도 해고 예고를 해야 하나요?'))
    rid = steps[-1][3]['request_id']
    server = [line for line in capsys.readouterr().out.splitlines() if line.startswith('[model-server]')]
    paths = [line.split()[2] for line in server if ' POST ' in line and line.endswith(f'rid={rid}')]
    assert paths == ['/v1/embeddings', '/v1/rerank']
    assert real_server.generation_requests == [('/v1/chat/completions', rid)]
    assert not any('수습' in line for line in server)  # question text is not in the model server log
    # the model list check (GET) uses the same id
    assert all(line.endswith(f'rid={rid}') for line in server if ' /v1/' in line)


def test_model_server_ignores_bad_request_id(env, real_server, capsys):
    c = TestClient(server_api.create_app(TEST_TOKEN, real_server))
    for rid in ('a b', 'x' * 33, '<script>', ''):
        c.get('/v1/models', headers={'Authorization': f'Bearer {TEST_TOKEN}', 'X-Request-Id': rid})
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith('[model-server] GET /v1/models')]
    assert len(lines) == 4 and all(line.endswith('rid=-') for line in lines)


def test_reranker_through_real_server_app(env, real_server):
    from lawbot.reranker import TASK, Reranker

    client = service.ModelServerClient('http://127.0.0.1:65535', TEST_TOKEN)
    cands = [{'doc': d, 'article_id': d} for d in ('긴 문서입니다 정말 긴', '짧음', '중간 길이')]
    out = Reranker(client, 'qwen3-reranker-4b').rerank('질문', cands, top_k=3)
    assert [h['doc'] for h in out] == ['짧음', '중간 길이', '긴 문서입니다 정말 긴']
    assert real_server.fixed['qwen3-reranker-4b'].calls == [TASK]


def test_server_errors_reach_web_app_as_known_types(env, real_server):
    a = service.load_app()

    llm = a.llm
    request = httpx.Request('POST', 'http://127.0.0.1:65534/v1/chat/completions')

    def unavailable(**kwargs):
        import openai

        raise openai.APIStatusError(
            'unavailable', response=httpx.Response(503, request=request), body={'message': 'unavailable'}
        )

    env.setattr(llm.client.chat.completions, 'create', unavailable)
    assert run(a, '질문').error.startswith('모델 서버가 준비되지 않았습니다')
    env.setenv('LAWBOT_PRO_MODEL', '없는-모델')
    with pytest.raises(RuntimeError, match='chat 없는-모델'):  # checked against /v1/models at startup
        service.load_app()


def test_generation_models_preserve_independent_revisions(env, real_server):
    app = service.load_app()
    client = app.llm.client
    models = service.generation_models(client)
    assert {row['id'] for row in models} == {app.profile.model.model}
    assert all(row['revision'] == 'synthetic-e2e' for row in models)
    assert all(row.get('type') is None and row.get('loaded') is None for row in models)


def test_generation_rejects_model_server_token(env, real_server):
    env.setenv('LAWBOT_LLM_API_KEY', TEST_TOKEN)
    with pytest.raises(ac.ModelServerError, match=r'생성 서버: HTTPStatusError \(HTTP 401\)') as exc:
        service.load_app()
    assert exc.value.status == 401


def test_check_deploy_skips_external_generation_discovery(env):
    from lawbot import check_deploy, deploy

    env.setenv('LAWBOT_LLM_BASE_URL', 'https://api.example.com/v1')
    env.setenv('LAWBOT_LLM_ALLOW_EXTERNAL', '1')

    async def unexpected_discovery(*args):
        raise AssertionError('External APIs must not be queried for chat models')

    env.setattr(service, 'probe_generation', unexpected_discovery)
    out = []
    check_deploy.check_model_server(deploy.get_profile(), out)
    assert not any(level == 'FAIL' for level, _ in out)


@pytest.mark.parametrize('wake', [False, True])
def test_deploy_cli_marks_only_explicit_wake(env, tmp_path, capsys, wake):
    from lawbot import check_deploy

    marker = tmp_path / 'last-use'
    env.setenv('LAWBOT_MODEL_USE_FILE', str(marker))
    env.setenv('LAWBOT_MODEL_SERVER_WAIT', '0')
    address = 'http://127.0.0.1:65535'

    async def request(self, method, url, **kwargs):
        assert method == 'GET' and marker.exists() is wake
        if wake:
            raise httpx.ConnectError(f'fake down {address}')
        if str(url).endswith('/health'):
            return httpx.Response(200, json={'ready': True})
        return httpx.Response(200, json={'data': [{'id': 'lawbot-emb-v4', 'type': 'embedding', 'loaded': True}]})

    env.setattr(service, 'ModelServerClient', ac.ModelServerClient)
    env.setattr(httpx.AsyncClient, 'request', request)
    with pytest.raises(SystemExit) as exc:
        check_deploy.main(['--wake'] if wake else [])
    assert exc.value.code == (1 if wake else 0)
    assert marker.exists() is wake
    output = capsys.readouterr().out
    assert address not in output
    if wake:
        assert 'ConnectError' in output
