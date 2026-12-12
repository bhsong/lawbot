"""OpenAI-compatible API (fake models + FastAPI TestClient).

The format is also checked with the official OpenAI SDK (the same client code must work against the cloud).
"""

import asyncio
import base64
import json
import subprocess
import sys
import threading
import time

import numpy as np
import openai
import pytest
from fastapi.testclient import TestClient

from lawbot_model_server import api

from .ms_fakes import AUTH, TOKEN, Compute, FakeEmbedder, FakeReranker, registry


@pytest.fixture
def reg():
    return registry()


@pytest.fixture
def client(reg):
    with TestClient(api.create_app(TOKEN, reg)) as c:
        yield c


def sdk(client):
    """The official OpenAI SDK calls this server through TestClient."""
    return openai.OpenAI(base_url='http://testserver/v1', api_key=TOKEN, http_client=client, max_retries=0)


# ---- Auth, readiness and size ----
@pytest.mark.parametrize('path', ['/health', '/v1/models'])
def test_token_required_everywhere(client, path):
    for headers in ({}, {'Authorization': 'Bearer wrong-token-000000'}, {'Authorization': TOKEN}):
        r = client.get(path, headers=headers)
        assert r.status_code == 401 and r.json()['error']['type'] == 'authentication_error'
        assert TOKEN not in r.text


@pytest.mark.parametrize(
    'path,body',
    [
        ('/v1/embeddings', {'model': 'emb', 'input': 'x'}),
        ('/v1/rerank', {'model': 'rr', 'query': 'q', 'documents': ['x']}),
    ],
)
def test_post_requires_token(client, path, body):
    for headers in ({}, {'Authorization': TOKEN}, {'Authorization': 'Bearer wrong-token-000000'}):
        response = client.post(path, headers=headers, json=body)
        assert response.status_code == 401
        assert response.json()['error']['type'] == 'authentication_error'


def test_not_ready_until_registry_set():
    app = api.create_app(TOKEN)
    with TestClient(app) as c:
        assert c.get('/health', headers=AUTH).json() == {'ready': False, 'commit': None}
        r = c.post('/v1/embeddings', headers=AUTH, json={'model': 'emb', 'input': 'x'})
        assert r.status_code == 503 and r.json()['error']['type'] == 'server_not_ready'
        app.state.registry = registry()
        assert c.get('/health', headers=AUTH).json() == {'ready': True, 'commit': None}


def test_body_too_large():
    with TestClient(api.create_app(TOKEN, registry(), max_body=100)) as c:
        r = c.post('/v1/embeddings', headers=AUTH, json={'model': 'emb', 'input': 'x' * 200})
        assert r.status_code == 413


async def _asgi_post(app, path, chunks, headers):
    consumed = 0
    messages = []

    async def receive():
        nonlocal consumed
        assert consumed < len(chunks), 'Request consumed an unexpected body chunk'
        body = chunks[consumed]
        consumed += 1
        return {'type': 'http.request', 'body': body, 'more_body': consumed < len(chunks)}

    async def send(message):
        messages.append(message)

    scope = {
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': 'POST',
        'scheme': 'http',
        'path': path,
        'raw_path': path.encode(),
        'query_string': b'',
        'headers': headers,
        'server': ('testserver', 80),
        'client': ('testclient', 123),
    }
    async with app.router.lifespan_context(app):
        await app(scope, receive, send)
    status = next(message['status'] for message in messages if message['type'] == 'http.response.start')
    body = b''.join(message.get('body', b'') for message in messages if message['type'] == 'http.response.body')
    return status, json.loads(body), consumed


@pytest.mark.parametrize('path', ['/v1/embeddings', '/v1/rerank'])
@pytest.mark.parametrize(
    'size_headers',
    [[], [(b'transfer-encoding', b'chunked')], [(b'content-length', b'1')]],
)
def test_streamed_body_stops_at_limit(reg, path, size_headers):
    headers = [(b'authorization', f'Bearer {TOKEN}'.encode()), *size_headers]
    app = api.create_app(TOKEN, reg, max_body=100)
    status, body, consumed = asyncio.run(_asgi_post(app, path, [b'x' * 60, b'x' * 41, b'x' * 200], headers))
    assert status == 413
    assert body['error']['type'] == 'invalid_request_error'
    assert '100' in body['error']['message']
    assert consumed == 2
    assert not reg.fixed['emb'].calls and not reg.fixed['rr'].calls


@pytest.mark.parametrize('authorization', [None, b'Bearer wrong-token-000000'])
@pytest.mark.parametrize('path', ['/v1/embeddings', '/v1/rerank'])
def test_streamed_body_authentication_precedes_receive(reg, path, authorization):
    headers = [(b'transfer-encoding', b'chunked')]
    if authorization is not None:
        headers.append((b'authorization', authorization))
    app = api.create_app(TOKEN, reg, max_body=1)
    status, body, consumed = asyncio.run(_asgi_post(app, path, [], headers))
    assert status == 401
    assert body['error']['type'] == 'authentication_error'
    assert consumed == 0


@pytest.mark.parametrize(
    'path,payload',
    [
        ('/v1/embeddings', {'model': 'emb', 'input': ['질문', '문서']}),
        ('/v1/rerank', {'model': 'rr', 'query': '질문', 'documents': ['문서']}),
    ],
)
def test_streamed_body_at_limit_preserves_inference(reg, path, payload):
    data = json.dumps(payload, ensure_ascii=False).encode()
    headers = [(b'authorization', f'Bearer {TOKEN}'.encode()), (b'transfer-encoding', b'chunked')]
    app = api.create_app(TOKEN, reg, max_body=len(data))
    status, body, consumed = asyncio.run(_asgi_post(app, path, [data[:1], b'', data[1:]], headers))
    assert status == 200
    assert consumed == 3
    if path == '/v1/embeddings':
        assert [item['index'] for item in body['data']] == [0, 1]
        assert all(len(item['embedding']) == 8 for item in body['data'])
        assert len(reg.fixed['emb'].calls) == 1
    else:
        assert body['results'][0]['index'] == 0
        assert len(reg.fixed['rr'].calls) == 1


def test_no_docs_endpoints(client):
    for path in ('/docs', '/openapi.json', '/redoc'):
        assert client.get(path, headers=AUTH).status_code == 404


def test_chat_route_is_not_served(client):
    response = client.post(
        '/v1/chat/completions',
        headers=AUTH,
        json={'model': 'chat-a', 'messages': [{'role': 'user', 'content': 'hello'}]},
    )
    assert response.status_code == 404


def test_models_are_embedding_and_rerank_only(client):
    data = client.get('/v1/models', headers=AUTH).json()['data']
    assert [(model['id'], model['type']) for model in data] == [('emb', 'embedding'), ('rr', 'rerank')]


def test_models_listing(client, reg):
    data = client.get('/v1/models', headers=AUTH).json()['data']
    assert [(m['id'], m['type'], m['loaded']) for m in data] == [
        ('emb', 'embedding', True),
        ('rr', 'rerank', True),
    ]
    assert all(m['object'] == 'model' for m in data)
    assert [m.id for m in sdk(client).models.list()] == ['emb', 'rr']


def test_bad_json(client):
    r = client.post('/v1/embeddings', headers=AUTH, content=b'{not json')
    assert r.status_code == 400 and 'JSON' in r.json()['error']['message']


def test_unknown_or_wrong_kind_model(client):
    for model in ('없음', 'rr'):
        r = client.post('/v1/embeddings', headers=AUTH, json={'model': model, 'input': 'x'})
        assert r.status_code == 404 and r.json()['error']['code'] == 'model_not_found'
    r = client.post('/v1/rerank', headers=AUTH, json={'model': 'emb', 'query': 'q', 'documents': ['x']})
    assert r.status_code == 404 and r.json()['error']['code'] == 'model_not_found'


def test_sdk_authentication_error(client):
    with pytest.raises(openai.AuthenticationError):
        openai.OpenAI(
            base_url='http://testserver/v1', api_key='wrong-key-0000000000', http_client=client, max_retries=0
        ).models.list()


def test_sdk_embeddings(client):
    r = sdk(client).embeddings.create(model='emb', input=['가나', '다'], encoding_format='float')
    assert [d.index for d in r.data] == [0, 1] and len(r.data[0].embedding) == 8


# ---- embeddings ----
def test_embeddings_float_and_base64_exact(client, reg):
    texts = ['수습 기간 해고', '연차']
    want = reg.fixed['emb'].encode(texts)
    f = client.post('/v1/embeddings', headers=AUTH, json={'model': 'emb', 'input': texts}).json()
    assert np.array_equal(np.array([d['embedding'] for d in f['data']], dtype=np.float32), want)
    b = client.post(
        '/v1/embeddings', headers=AUTH, json={'model': 'emb', 'input': texts, 'encoding_format': 'base64'}
    ).json()
    got = np.stack([np.frombuffer(base64.b64decode(d['embedding']), dtype='<f4') for d in b['data']])
    assert np.array_equal(got, want)  # float32 bits as is


def test_embeddings_options_reach_encoder(client, reg):
    client.post(
        '/v1/embeddings',
        headers=AUTH,
        json={'model': 'emb', 'input': '질문', 'input_type': 'query', 'max_seq_length': 2304},
    )
    client.post('/v1/embeddings', headers=AUTH, json={'model': 'emb', 'input': ['문서1', '문서2']})
    assert reg.fixed['emb'].calls[-2:] == [(['질문'], 'query', 2304), (['문서1', '문서2'], 'document', None)]


def test_embeddings_bad_requests(client):
    for body in (
        {'model': 'emb', 'input': []},
        {'model': 'emb', 'input': [[1, 2]]},  # token arrays are not accepted
        {'model': 'emb', 'input': 'x', 'input_type': 'passage'},
        {'model': 'emb', 'input': 'x', 'dimensions': 4},
    ):
        assert client.post('/v1/embeddings', headers=AUTH, json=body).status_code == 400, body


# ---- rerank ----
def test_rerank_sorted_ties_by_index(client, reg):
    FakeReranker.scores = {'a': 0.5, 'b': 0.9, 'c': 0.9, 'd': 0.1}
    r = client.post(
        '/v1/rerank',
        headers=AUTH,
        json={'model': 'rr', 'query': '질문', 'documents': ['a', 'b', 'c', 'd'], 'instruction': '법령 검색'},
    ).json()
    assert [(x['index'], x['relevance_score']) for x in r['results']] == [(1, 0.9), (2, 0.9), (0, 0.5), (3, 0.1)]
    assert reg.fixed['rr'].calls[-1] == ('질문', ['a', 'b', 'c', 'd'], '법령 검색')
    top = client.post(
        '/v1/rerank',
        headers=AUTH,
        json={'model': 'rr', 'query': 'q', 'documents': ['a', 'b', 'c'], 'top_n': 1, 'return_documents': True},
    ).json()['results']
    assert top == [{'index': 1, 'relevance_score': 0.9, 'document': {'text': 'b'}}]


def test_rerank_errors(client, reg):
    assert (
        client.post('/v1/rerank', headers=AUTH, json={'model': 'rr', 'query': '', 'documents': ['a']}).status_code
        == 400
    )
    assert (
        client.post('/v1/rerank', headers=AUTH, json={'model': 'rr', 'query': 'q', 'documents': []}).status_code == 400
    )

    def bad(*a):
        raise RuntimeError('리랭커 점수가 올바르지 않습니다')

    reg.fixed['rr'].score = bad
    r = client.post('/v1/rerank', headers=AUTH, json={'model': 'rr', 'query': 'q', 'documents': ['a']})
    assert r.status_code == 500 and r.json()['error']['code'] == 'RuntimeError'


# ---- Model computation on a single GPU thread ----
def test_model_calls_never_overlap(reg):
    """Concurrent requests never overlap model computation; it runs on one thread only (MLX, MPS)."""
    FakeEmbedder.delay = 0.01
    with TestClient(api.create_app(TOKEN, reg)) as c:

        def rank():
            response = c.post('/v1/rerank', headers=AUTH, json={'model': 'rr', 'query': 'q', 'documents': ['x']})
            assert response.status_code == 200

        def embed():
            for _ in range(5):
                response = c.post('/v1/embeddings', headers=AUTH, json={'model': 'emb', 'input': 'x'})
                assert response.status_code == 200
                time.sleep(0.005)

        ts = [threading.Thread(target=f) for f in (rank, embed, rank, embed)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
    assert Compute.overlaps == 0 and len(Compute.threads) == 1
    assert len(reg.fixed['emb'].calls) == 10 and len(reg.fixed['rr'].calls) == 2


def test_package_does_not_import_chatbot_or_ui():
    code = (
        'import sys, lawbot_model_server.api, lawbot_model_server.server, lawbot_model_server.check; '
        'print([m for m in ("lawbot", "gradio", "pandas") if m in sys.modules])'
    )
    out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == '[]'


def test_health_has_no_generation_runtime(client):
    assert client.get('/health?runtime=1').status_code == 401
    assert client.get('/health?runtime=1', headers=AUTH).json() == {'ready': True, 'commit': None}
