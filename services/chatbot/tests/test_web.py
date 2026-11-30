# tests/test_web.py  →  새 화면 API (lawbot.web): 로그인·설정·채팅 SSE·피드백·정적 파일 (가짜 모델, 같은 프로세스 TestClient)
# 실제 프로세스로 띄우는 검사(대기열·연결 끊김)는 test_web_integration.py
import asyncio
import json
import os
import subprocess
import sys
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import datetime, time
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import OpenAI

import lawbot.service as service
from admin_test_data import seed_qa
from conftest import ADMIN_PW, ADMIN_USER, set_auth
from fakes import HITS, FakeLLM, FakeRetriever, intercept_probes
from lawbot import api_client, envfile, feedback, feedback_store, settings, view, web
from lawbot.api_client import ModelServerTimeout
from lawbot.db import connection, migrate
from lawbot.llm import LLM
from lawbot.qa_rules import latest_rows
from lawbot_common import readiness

USER, PW = 'tester', 'test-only-pw'  # 테스트 전용 가짜 값
QUESTION = view.EXAMPLES[0]
CHUNKS = ['【결론】\n예고해야', ' 합니다.\n\n【근거 조문】\n근로기준법 제26조\n\n【설명】\n- 설명']


@pytest.fixture
def lawbot(env):
    env.setattr(FakeLLM, 'chunks', CHUNKS)
    env.setattr(service, 'Retriever', FakeRetriever)
    env.setattr(service, 'LLM', FakeLLM)
    env.setattr(web, 'LOGIN_FAIL_DELAY', 0)
    return service.load_app()


def make_client(lawbot, **kw):
    return TestClient(web.create_app(lawbot, (USER, PW), **kw))


@pytest.fixture
def client(lawbot):
    with make_client(lawbot) as c:
        yield c


def login(c, user=USER, pw=PW):
    return c.post('/api/login', json={'user': user, 'password': pw})


@pytest.fixture
def authed(client):
    assert login(client).status_code == 200
    return client


def events(r):
    """SSE 응답 → [(이벤트, 데이터)]"""
    assert r.status_code == 200, r.text
    assert r.headers['content-type'].startswith('text/event-stream')
    out = []
    for block in r.text.split('\n\n'):
        lines = dict(line.split(': ', 1) for line in block.splitlines() if line)
        if lines:
            out.append((lines['event'], json.loads(lines['data'])))
    return out


def chat(c, question=QUESTION):
    return c.post('/api/chat', json={'question': question})


def names(evs):
    return [e for e, _ in evs]


# ---- 로그인 ----
PROTECTED = [
    ('GET', '/api/me'),
    ('GET', '/api/config'),
    ('POST', '/api/model-use'),
    ('POST', '/api/chat'),
    ('POST', '/api/feedback'),
    ('POST', '/api/logout'),
]


def test_api_requires_login(client, env):
    calls = []
    env.setattr(web, 'ask', lambda *a, **kw: calls.append(a) or iter(()))
    for method, path in PROTECTED:
        r = client.request(method, path, json={'question': QUESTION})
        assert r.status_code == 401, (method, path)
        assert r.headers.get('cache-control') == 'no-store'
        assert '노동법' not in r.text and 'Lawbot Pro' not in r.text  # 설정·모델 정보가 나가지 않음
    assert calls == []


def test_only_authenticated_use_touches_model_marker(client, env, tmp_path):
    marker = tmp_path / 'last-use'
    env.setenv('LAWBOT_MODEL_USE_FILE', str(marker))
    assert client.get('/').status_code in (200, 404)
    assert client.post('/api/model-use', json={}).status_code == 401
    assert chat(client).status_code == 401
    assert login(client, pw='wrong').status_code == 401
    assert not marker.exists()
    assert login(client).status_code == 200
    assert marker.read_bytes() == b''


@pytest.mark.parametrize('use', ['page', 'question'])
def test_authenticated_page_or_question_touches_model_marker(authed, env, tmp_path, use):
    marker = tmp_path / 'last-use'
    env.setenv('LAWBOT_MODEL_USE_FILE', str(marker))
    if use == 'page':
        assert authed.post('/api/model-use', json={}).status_code == 204
    else:
        assert events(chat(authed))[-1][0] == 'done'
    assert marker.read_bytes() == b''


@pytest.mark.parametrize('role', ['embedding', 'rerank', 'chat'])
def test_page_warm_does_not_bypass_revision_check(lawbot, env, model_server, role):
    from fakes import FakeOpenAI

    clock = [0]
    env.setattr(service, 'monotonic', lambda: clock[0], raising=False)
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    app = service.load_app()
    source = FakeOpenAI if role == 'chat' else model_server
    cards = service.generation_models(app.llm.client) if role == 'chat' else model_server.instances[-1].models()
    card = next(row for row in cards if role == 'chat' or row['type'] == role)
    revision = card.get('revision')

    with make_client(app) as client:
        assert login(client).status_code == 200
        clock[0] = 61
        card['revision'] = 'swapped-revision'
        source.available = cards
        assert client.post('/api/model-use', json={}).status_code == 204
        searches = []
        original = FakeRetriever.search

        def search(self, *args, **kwargs):
            searches.append(args[0])
            return original(self, *args, **kwargs)

        env.setattr(FakeRetriever, 'search', search)
        for turn in range(2):
            event, data = events(chat(client))[-1]
            assert event == 'error' and data['kind'] == 'model_server'
            if turn == 0:
                card['revision'] = revision  # A mismatch stays latched even if the server changes back.
        assert not searches


@pytest.mark.parametrize('fail', [False, True])
def test_question_holds_model_use_through_streaming(authed, env, fail):
    active = []

    @contextmanager
    def keep():
        active.append(True)
        try:
            yield
        finally:
            active.pop()

    original = FakeLLM.stream

    def stream(*args, **kwargs):
        for chunk in original(*args, **kwargs):
            assert active == [True]
            yield chunk
            if fail:
                raise api_client.ModelServerError('fake generation failure')

    env.setattr(web, 'keep_models_in_use', keep, raising=False)
    env.setattr(FakeLLM, 'stream', stream)
    assert events(chat(authed))[-1][0] == ('error' if fail else 'done')
    assert active == []


@pytest.mark.integration
@pytest.mark.parametrize('disconnect', [False, True])
def test_trickling_readiness_does_not_keep_chat_slot(lawbot, env, disconnect):
    async def exercise():
        metadata_started, disconnected, release_trickle = asyncio.Event(), asyncio.Event(), asyncio.Event()
        posts = 0
        trickle = False
        active = 0

        @contextmanager
        def keep():
            nonlocal active
            active += 1
            try:
                yield
            finally:
                active -= 1

        async def fake_generation(reader, writer):
            nonlocal posts
            try:
                header = (await reader.readuntil(b'\r\n\r\n')).decode()
                method, path, _ = header.splitlines()[0].split()
                model = lawbot.profile.model.model
                if method == 'GET':
                    assert path == '/v1/models'
                    payload = json.dumps({'object': 'list', 'data': [{'id': model, 'revision': 'stable'}]}).encode()
                    status = b'200 OK'
                else:
                    assert method == 'POST' and path == '/v1/chat/completions'
                    headers = dict(line.lower().split(': ', 1) for line in header.splitlines()[1:] if ': ' in line)
                    await reader.readexactly(int(headers['content-length']))
                    posts += 1
                    if posts == 1:
                        status = b'503 Service Unavailable'
                        payload = b'{"error":{"type":"server_not_ready"}}'
                    else:
                        status = b'200 OK'
                        chunk = {
                            'choices': [{'index': 0, 'delta': {'content': ''.join(CHUNKS)}, 'finish_reason': 'stop'}]
                        }
                        payload = f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n'.encode()
                content_type = b'text/event-stream' if method == 'POST' and posts > 1 else b'application/json'
                writer.write(
                    b'HTTP/1.1 '
                    + status
                    + b'\r\nConnection: close\r\nContent-Type: '
                    + content_type
                    + f'\r\nContent-Length: {len(payload)}\r\n\r\n'.encode()
                )
                if method == 'GET' and trickle:
                    metadata_started.set()
                    for octet in payload:
                        if release_trickle.is_set():
                            break
                        writer.write(bytes([octet]))
                        await writer.drain()
                        await asyncio.sleep(0.02)
                else:
                    writer.write(payload)
                    await writer.drain()
            except ConnectionError, asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()
                with suppress(ConnectionError):
                    await writer.wait_closed()

        env.setattr(web, 'keep_models_in_use', keep, raising=False)
        env.setattr(service, 'LLM', LLM)
        env.setattr(service, 'OpenAI', OpenAI)

        async def generation_probe(budget, url, token):
            return await budget.models(f'{url}/models', token, '생성 서버')

        env.setattr(service, 'probe_generation', generation_probe)
        async with await asyncio.start_server(fake_generation, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = replace(lawbot.settings, llm_url=f'http://127.0.0.1:{port}/v1', server_wait=2 if disconnect else 0.2)
            app = await asyncio.to_thread(service.load_app, cfg)
            api = web.create_app(app, (USER, PW), dist=None)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://test') as client:
                assert (await client.post('/api/login', json={'user': USER, 'password': PW})).status_code == 200
                body = json.dumps({'question': QUESTION}).encode()
                received, output = False, []

                async def receive():
                    nonlocal received
                    if not received:
                        received = True
                        return {'type': 'http.request', 'body': body}
                    await disconnected.wait()
                    return {'type': 'http.disconnect'}

                async def send(message):
                    output.append(message.get('body', b''))

                scope = {
                    'type': 'http',
                    'method': 'POST',
                    'path': '/api/chat',
                    'query_string': b'',
                    'headers': [
                        (b'content-type', b'application/json'),
                        (b'cookie', f'{web.COOKIE}={client.cookies.get(web.COOKIE)}'.encode()),
                    ],
                }
                trickle = True
                first = asyncio.create_task(api(scope, receive, send))
                try:
                    await asyncio.wait_for(metadata_started.wait(), 1)
                    if disconnect:
                        assert active == 1
                        disconnected.set()
                    await asyncio.wait_for(first, 0.5)
                    assert active == 0 and posts == 1
                    if not disconnect:
                        assert b'event: error' in b''.join(output)
                    trickle = False
                    second = await asyncio.wait_for(client.post('/api/chat', json={'question': QUESTION}), 1)
                    assert events(second)[-1][0] == 'done' and posts == 2
                finally:
                    disconnected.set()
                    release_trickle.set()
                    with suppress(asyncio.CancelledError):
                        await first

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ('mode', 'posts', 'slept', 'final'),
    [
        ('recover', 2, 1, 'done'),
        ('refused', 2, 1, 'done'),
        ('expires', 1, 60, 'error'),
        ('router_expires', 1, 60, 'error'),
        ('fails_again', 2, 1, 'error'),
        ('router_fails_again', 2, 1, 'error'),
        ('unauthorized', 1, 0, 'error'),
        ('wrong_id', 1, 0, 'error'),
        ('missing', 1, 1, 'error'),
        ('swapped', 1, 1, 'error'),
    ],
)
def test_question_waits_once_without_replaying_search(lawbot, env, mode, posts, slept, final):
    clock = SimpleNamespace(now=0)
    sleeps, calls = [], []
    revision = 'stub-revision'

    async def sleep(seconds):
        sleeps.append(seconds)
        clock.now += seconds

    def not_ready():
        return httpx.Response(503, json={'error': {'type': 'server_not_ready', 'message': 'Loading'}})

    def handle(request):
        if request.url.path == '/v1/models':
            if calls and (mode in ('expires', 'router_expires') or clock.now == 0):
                return not_ready()
            models = [{'id': lawbot.profile.model.model, 'revision': revision}]
            if calls and mode == 'swapped':
                models[0]['revision'] = 'changed'
            if calls and mode == 'missing':
                models = []
            return httpx.Response(200, json={'object': 'list', 'data': models})
        assert request.url.path == '/v1/chat/completions'
        calls.append(clock.now)
        if mode == 'unauthorized':
            return httpx.Response(401, json={'error': {'message': 'Unauthorized'}})
        if mode == 'wrong_id':
            return httpx.Response(404, json={'error': {'message': 'Missing model'}})
        if mode == 'refused' and len(calls) == 1:
            raise httpx.ConnectError('Connection refused', request=request)
        if len(calls) == 1 or mode in ('fails_again', 'router_fails_again'):
            return not_ready()
        chunk = {'choices': [{'index': 0, 'delta': {'content': ''.join(CHUNKS)}, 'finish_reason': 'stop'}]}
        return httpx.Response(200, text=f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n')

    search = []
    original_search = FakeRetriever.search

    def record_search(self, *args, **kw):
        search.append(args[0])
        return original_search(self, *args, **kw)

    env.setattr(FakeRetriever, 'search', record_search)
    env.setattr(service, 'LLM', LLM)
    router = mode.startswith('router_')
    env.setattr(web, 'is_calculation_question', lambda _: router)

    async def generation_probe(budget, url, token):
        return await budget.models(f'{url}/models', token, '생성 서버')

    intercept_probes(env, handle)
    env.setattr(service, 'probe_generation', generation_probe)
    env.setattr(readiness, 'monotonic', lambda: clock.now)
    env.setattr(readiness, 'sleep', sleep)
    with OpenAI(
        base_url=lawbot.settings.llm_url,
        api_key=lawbot.settings.llm_key,
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handle)),
    ) as generation:
        env.setattr(service, 'OpenAI', lambda **kw: generation)
        app = service.load_app()
        with make_client(app) as c:
            assert login(c).status_code == 200
            evs = events(chat(c))
            if mode == 'swapped':
                assert events(chat(c))[-1][1]['kind'] == 'model_server'

    notices = [i for i, e in enumerate(evs) if e == ('status', {'text': '모델 준비 중'})]
    assert len(notices) == (mode not in ('unauthorized', 'wrong_id'))
    if notices:
        assert notices[0] < len(evs) - 1
    assert evs[-1][0] == final
    if final == 'error':
        assert evs[-1][1]['kind'] == ('config' if mode == 'wrong_id' else 'model_server')
    else:
        assert '예고해야 합니다' in evs[-1][1]['text']
    assert len(search) == (0 if router else 1)
    assert len(calls) == posts
    assert sleeps == [1] * slept


@pytest.mark.parametrize('path', ['/v1/embeddings', '/v1/rerank'])
def test_search_resumes_only_the_unready_model_call(lawbot, env, path):
    model_id = lawbot.profile.emb_model
    posts, probes = [], []
    clock = SimpleNamespace(now=0)

    async def sleep(seconds):
        clock.now += seconds

    def reply(request):
        if request.url.path == '/health':
            if posts:
                probes.append(clock.now)
            return httpx.Response(200, json={'ready': not posts or clock.now > 0})
        if request.url.path == '/v1/models':
            return httpx.Response(200, json={'data': [{'id': model_id, 'type': 'embedding', 'loaded': True}]})
        assert request.method == 'POST' and request.url.path == path
        posts.append(request.content)
        if len(posts) == 1:
            return httpx.Response(503, json={'error': {'code': 'server_not_ready', 'message': 'Loading'}})
        data = (
            {'data': [{'index': 0, 'embedding': 'AACAPw=='}]}
            if path == '/v1/embeddings'
            else {'results': [{'index': 0, 'relevance_score': 1}]}
        )
        return httpx.Response(200, json=data)

    class Search(FakeRetriever):
        def search(self, query, k=3):
            client = self.args[0][0].client
            if path == '/v1/embeddings':
                client.embed(model_id, [query], input_type='query')
            else:
                client.rerank('synthetic-reranker', query, [HITS[0]['doc']])
            return super().search(query, k)

    env.setattr(service, 'Retriever', Search)
    with httpx.Client(base_url=lawbot.settings.model_server, transport=httpx.MockTransport(reply)) as http:
        env.setattr(
            service, 'ModelServerClient', lambda url, token: api_client.ModelServerClient(url, token, http=http)
        )
        intercept_probes(env, reply)
        env.setattr(readiness, 'monotonic', lambda: clock.now)
        env.setattr(readiness, 'sleep', sleep)
        app = service.load_app()
        with make_client(app) as c:
            assert login(c).status_code == 200
            evs = events(chat(c))
    assert ('status', {'text': '모델 준비 중'}) in evs
    assert evs[-1][0] == 'done'
    assert len(posts) == 2 and posts[0] == posts[1]
    assert probes == [0, 1]


def test_authenticated_api_responses_are_not_stored(client):
    assert login(client).headers.get('cache-control') == 'no-store'
    assert client.get('/api/me').headers.get('cache-control') == 'no-store'
    assert client.get('/api/config').headers.get('cache-control') == 'no-store'
    assert chat(client).headers.get('cache-control') == 'no-store'


def test_login_rate_limit_without_admin(client, env):
    now = [0.0]
    env.setattr(web, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    for _ in range(5):
        response = login(client, pw='wrong')
        assert response.status_code == 401 and 'set-cookie' not in response.headers
    assert login(client).status_code == 429
    now[0] = 15 * 60
    assert login(client).status_code == 200


@pytest.mark.parametrize(
    'body',
    [
        {'user': USER, 'password': 'wrong'},
        {'user': 'other', 'password': PW},
        {'user': USER},
        {'user': USER, 'password': 1},
        [],
    ],
)
def test_bad_login_rejected(client, body):
    r = client.post('/api/login', json=body)
    assert r.status_code == 401
    assert 'set-cookie' not in r.headers
    assert client.get('/api/me').status_code == 401


def test_login_sets_private_cookie_and_logout(client):
    r = login(client)
    assert r.status_code == 200 and r.json() == {'user': USER}
    cookie = r.headers['set-cookie'].lower()
    assert 'httponly' in cookie and 'samesite=strict' in cookie and 'path=/' in cookie
    assert PW not in r.headers['set-cookie']
    assert client.get('/api/me').json() == {'user': USER}
    assert client.post('/api/logout', json={}).status_code == 200
    assert client.get('/api/me').status_code == 401


def test_cookie_secure_only_over_https(lawbot):
    """Tailscale 등 https 프록시(X-Forwarded-Proto)를 거치면 Secure. 127.0.0.1의 http에서는 빼야 쿠키가 저장된다"""
    app = web.create_app(lawbot, (USER, PW))
    with TestClient(app, base_url='https://testserver') as c:
        assert 'secure' in login(c).headers['set-cookie'].lower()
    with TestClient(app) as c:
        assert 'secure' not in login(c).headers['set-cookie'].lower()


def test_post_must_be_json(client):
    r = client.post('/api/login', data={'user': USER, 'password': PW})
    assert r.status_code == 415
    login(client)
    r = client.post('/api/chat', content='question=x', headers={'content-type': 'text/plain'})
    assert r.status_code == 415


def test_session_cookie_from_other_app_is_rejected(lawbot):
    """서버를 다시 띄우면 세션이 비어 다시 로그인해야 한다 (메모리 세션)"""
    with make_client(lawbot) as a, make_client(lawbot) as b:
        login(a)
        b.cookies.update(a.cookies)
        assert b.get('/api/me').status_code == 401


@pytest.fixture
def admin_app(lawbot, env, tmp_path, admin_hash):
    path = tmp_path / 'private' / 'lawbot.db'
    migrate.init(path)
    seed_qa(path)
    set_auth(env, USER, PW)
    env.setenv('LAWBOT_DB', str(path))
    env.setenv('LAWBOT_ADMIN_USER', ADMIN_USER)
    env.setenv('LAWBOT_ADMIN_PW_HASH', admin_hash)
    env.setattr(web, 'load_app', lambda _: lawbot)
    env.setattr(web, 'require_build', lambda _: None)
    apps = []
    env.setattr(web.uvicorn, 'run', lambda app, **_: apps.append(app))
    web.main([])
    return apps[0], path


def test_roles_are_assigned_from_credentials(admin_app, env):
    from lawbot import auth

    app, _ = admin_app
    verify = auth.verify_password
    calls = []

    def record_verify(password, encoded):
        calls.append(encoded)
        return verify(password, encoded)

    env.setattr(auth, 'verify_password', record_verify)
    with TestClient(app) as c:
        regular = c.post('/api/login', json={'user': USER, 'password': PW, 'role': 'admin'})
        assert regular.json() == {'user': USER}
        assert c.get('/api/me').json() == {'user': USER, 'role': 'user'}
        admin = c.post('/api/login', json={'user': ADMIN_USER, 'password': ADMIN_PW, 'role': 'user'})
        assert admin.json() == {'user': ADMIN_USER}
        assert c.get('/api/me').json() == {'user': ADMIN_USER, 'role': 'admin'}
        unknown = login(c, 'fixture-unknown', ADMIN_PW)
        assert unknown.status_code == 401
        assert len(calls) == 3 and calls[0] == calls[2] != calls[1]
        cookie = admin.headers['set-cookie'].lower()
        assert all(value in cookie for value in ('httponly', 'samesite=strict', 'path=/')) and 'secure' not in cookie


def test_login_limit_expires_and_counts_by_user(admin_app, env):
    app, _ = admin_app
    original_time = web.time
    now = [0.0]
    env.setattr(web, 'time', SimpleNamespace(monotonic=lambda: now[0], strftime=original_time.strftime))
    with TestClient(app) as c:
        for _ in range(5):
            assert login(c, ADMIN_USER, 'bad-test-password').status_code == 401
        assert login(c, ADMIN_USER, ADMIN_PW).status_code == 429
        assert login(c).status_code == 200
        now[0] = 899
        assert login(c, ADMIN_USER, ADMIN_PW).status_code == 429
        now[0] = 900
        assert login(c, ADMIN_USER, ADMIN_PW).status_code == 200


def test_admin_login_audit_records_only_safe_fields(admin_app, admin_hash, env):
    app, path = admin_app

    def unexpected_check(*args, **kwargs):
        pytest.fail('Audit write revalidated the DB path')

    env.setattr(connection, 'check_private', unexpected_check)
    with TestClient(app) as c:
        bad = c.post('/api/login', json={'user': ADMIN_USER, 'password': 'bad-test-password', 'session_id': 'fake-sid'})
        assert bad.status_code == 401
        assert login(c).status_code == 200
        good = login(c, ADMIN_USER, ADMIN_PW)
        assert good.status_code == 200
        token = c.cookies[web.COOKIE]
        sid = app.state.sessions.get(token)[1]
    with connection.connect(path) as conn:
        rows = conn.execute(
            'SELECT actor, role, action, target_type, target_id, summary FROM audit_events ORDER BY event_id'
        ).fetchall()
    assert [row[:3] for row in rows] == [(ADMIN_USER, 'admin', 'login_fail'), (ADMIN_USER, 'admin', 'login_ok')]
    serialized = str(rows)
    assert all(
        secret not in serialized for secret in (ADMIN_PW, admin_hash, 'bad-test-password', 'fake-sid', token, sid)
    )


def external_login(c, user, pw):
    return c.post('/api/login', json={'user': user, 'password': pw}, headers={'CF-Connecting-IP': '203.0.113.7'})


def test_external_admin_login_looks_like_an_unknown_user(admin_app, env):
    app, _ = admin_app
    checked = []
    verify = web.auth_logic.verify_password
    env.setattr(web.auth_logic, 'verify_password', lambda pw, stored: checked.append(stored) or verify(pw, stored))
    with TestClient(app) as c:
        admin = [external_login(c, ADMIN_USER, ADMIN_PW).status_code for _ in range(6)]
        unknown = [external_login(c, 'nobody', ADMIN_PW).status_code for _ in range(6)]
    assert admin == unknown == [401] * 5 + [429]
    assert checked == [web.auth_logic.DUMMY_HASH] * 10


def test_external_lockout_does_not_lock_tailnet_logins(admin_app):
    app, _ = admin_app
    with TestClient(app) as c:
        for user in (ADMIN_USER, USER):
            for _ in range(5):
                assert external_login(c, user, 'bad-test-password').status_code == 401
            assert external_login(c, user, 'bad-test-password').status_code == 429
        assert login(c).status_code == 200
        assert login(c, ADMIN_USER, ADMIN_PW).status_code == 200


def test_cloudflare_requests_cannot_use_admin(admin_app):
    app, path = admin_app
    external = {'CF-Connecting-IP': '203.0.113.7'}
    with TestClient(app) as c:
        assert c.get('/api/admin/feedbacks', headers=external).status_code == 404
        for _ in range(5):
            assert external_login(c, ADMIN_USER, ADMIN_PW).status_code == 401
        assert login(c, ADMIN_USER, ADMIN_PW).status_code == 200
        assert c.get('/api/admin/feedbacks').status_code == 200
        assert c.get('/api/admin/feedbacks', headers=external).status_code == 404
        user = c.post('/api/login', json={'user': USER, 'password': PW}, headers=external)
        assert user.status_code == 200
        assert c.get('/api/me', headers=external).json()['role'] == 'user'
    with connection.connect(path) as conn:
        actions = [row[0] for row in conn.execute('SELECT action FROM audit_events ORDER BY event_id')]
    assert actions == ['login_ok']


def test_admin_audit_failure_does_not_block_login(admin_app, admin_hash, caplog):
    app, path = admin_app
    with connection.connect(path, write=True) as conn:
        conn.execute("CREATE TRIGGER fail_audit BEFORE INSERT ON audit_events BEGIN SELECT RAISE(ABORT, 'test'); END")
    with TestClient(app) as c:
        assert login(c, ADMIN_USER, 'bad-test-password').status_code == 401
        assert login(c, ADMIN_USER, ADMIN_PW).status_code == 200
        assert c.get('/api/me').json() == {'user': ADMIN_USER, 'role': 'admin'}
    assert '감사 기록' in caplog.text and all(secret not in caplog.text for secret in (ADMIN_PW, admin_hash))


def test_admin_scrypt_does_not_block_other_users_chat(admin_app, env):
    from lawbot import auth

    app, _ = admin_app
    started, release = Event(), Event()
    verify = auth.verify_password

    def pause_verify(password, encoded):
        started.set()
        assert release.wait(5), 'Chat could not finish during password verification'
        return verify(password, encoded)

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url='http://testserver') as regular,
            httpx.AsyncClient(transport=transport, base_url='http://testserver') as administrator,
        ):
            assert (await login(regular)).status_code == 200
            env.setattr(auth, 'verify_password', pause_verify)
            pending = asyncio.create_task(login(administrator, ADMIN_USER, ADMIN_PW))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                result = await asyncio.wait_for(chat(regular), timeout=2)
                assert events(result)[-1][0] == 'done' and not pending.done()
            finally:
                release.set()
                response = await asyncio.wait_for(pending, timeout=5)
            assert response.status_code == 200

    asyncio.run(exercise())


def test_chat_needs_no_model_or_format_and_shows_concise_answer(authed):
    r = authed.post('/api/chat', json={'question': QUESTION})
    done = events(r)[-1]
    assert done[0] == 'done' and done[1]['text'].startswith('예고해야 합니다.') and '【결론】' not in done[1]['text']


# ---- 설정 ----
def test_config(authed, lawbot):
    cfg = authed.get('/api/config').json()
    assert cfg['title'] == 'Lawbot'
    assert cfg['intro'].endswith(view.DISCLAIMER) and cfg['notice'] == view.data_notice(lawbot)
    assert not {'models', 'disabled', 'default_model', 'formats'} & cfg.keys()
    assert cfg['examples'] == [
        '해고 예고 없이 갑자기 해고되면 어떻게 하나요?',
        '최저임금보다 적게 주기로 한 근로계약은 효력이 있나요?',
        '육아휴직을 썼다고 불이익을 줘도 되나요?',
    ]
    assert cfg['sources_title'] == view.sources_title(lawbot)
    assert cfg['feedback'] == {'enabled': False, 'reasons': []}
    assert 'token' not in json.dumps(cfg).lower()


def test_v5_config_has_cache_labor_and_tax_examples(lawbot, env):
    env.setenv('LAWBOT_PROFILE', 'v5')
    with make_client(service.load_app()) as c:
        login(c)
        cfg = c.get('/api/config').json()
    assert cfg['examples'] == [
        '연장근로 수당을 지급하는 대신 휴가를 주려면 어떤 절차가 필요한가요?',
        '해고 예고 없이 갑자기 해고되면 어떻게 하나요?',
        '총급여 5천만 원, 본인 병원비 300만 원, 실손보험금 100만 원이면 의료비 세액공제액은 얼마인가요?',
    ]


# ---- 채팅 ----
def test_chat_streams_events_in_order(authed):
    evs = events(chat(authed))
    n = names(evs)
    assert n[0] == 'status' and '조문 검색' in evs[0][1]['text']
    assert n[1] == 'sources' and n[-1] == 'done'
    assert n.count('sources') == 2 and 'answer' in n
    first_sources = evs[1][1]
    assert first_sources['groups'] == [
        {'label': None, 'open': True, 'items': [web.source_item(h) for h in HITS]}
    ]  # 생성 중에는 모두 펼침
    final_sources = [d for e, d in evs if e == 'sources'][-1]
    assert [(g['label'], g['open'], [i['title'] for i in g['items']]) for g in final_sources['groups']] == [
        (view.CITED_LABEL, True, ['근로기준법 제26조 해고의 예고']),
        ('검색만 된 조문', False, ['근로기준법 제36조 금품 청산']),
    ]
    answers = [d['text'] for e, d in evs if e == 'answer']
    assert answers[0] == '예고해야' and answers == sorted(answers, key=len)  # 화면 글 전체가 늘어남
    stats = [d['text'] for e, d in evs if e == 'stats']
    assert '완료' in stats[-1] and all('완료' not in s for s in stats[:-1])
    done = evs[-1][1]
    assert '예고해야 합니다' in done['text'] and done['turn_id'] is None  # 피드백이 꺼져 있으면 turn_id 없음


def test_default_chat_matches_wire_contract(authed, lawbot, tmp_path, env):
    request_log = tmp_path / 'requests.jsonl'
    lawbot.settings = replace(lawbot.settings, request_log=request_log)
    env.setattr(service, 'uuid', SimpleNamespace(uuid4=lambda: SimpleNamespace(hex='0123456789ab' * 3)))
    env.setattr(
        service, 'time', SimpleNamespace(perf_counter=lambda: 1.0, strftime=lambda _: '2026-11-15T00:00:00+0000')
    )
    env.setattr(web, 'time', SimpleNamespace(perf_counter=lambda: 1.0, monotonic=web.time.monotonic))
    response = chat(authed, question='해고 통보 전에 예고를 해야 하나요?')
    assert response.status_code == 200
    assert response.headers['content-type'] == 'text/event-stream; charset=utf-8'
    baseline = json.loads((Path(__file__).parent / 'fixtures/chat_wire_contract.json').read_bytes())
    assert response.content == baseline['response_body'].encode()
    record = json.loads(request_log.read_bytes())
    assert {name: record.pop(name) for name in tuple(record) if name.startswith('concl_cite_')} == {
        'concl_cite_ok': 0,
        'concl_cite_outside': 0,
        'concl_cite_wrong_law': 0,
        'concl_cite_nonexistent': 0,
        'concl_cite_ambiguous': 0,
    }
    assert record.pop('clarify_status') == 'skipped'
    assert record == json.loads(baseline['request_log'])


def test_chat_item_fields(authed):
    item = web.source_item(HITS[0])
    assert item == {
        'title': '근로기준법 제26조 해고의 예고',
        'scores': view.source_scores(HITS[0]),
        'body': '사용자는 근로자를 해고하려면 적어도 30일 전에 예고를 하여야 한다.',
        'decree': False,
    }


def test_chat_empty_answer(authed, env):
    env.setattr(FakeLLM, 'chunks', [''])
    evs = events(chat(authed))
    assert evs[-1][0] == 'done' and evs[-1][1]['text'] == view.EMPTY


@pytest.mark.parametrize(
    'body',
    [
        {'question': '  '},
        {},
        [],
        {'question': 3},
        {'question': 'x' * (web.MAX_QUESTION + 1)},
    ],
)
def test_chat_invalid_inputs(authed, env, body):
    calls = []
    env.setattr(web, 'ask', lambda *a, **kw: calls.append(a) or iter(()))
    r = authed.post('/api/chat', json=body)
    assert r.status_code == 400 and r.json()['detail']
    assert calls == []


def test_chat_rejects_body_over_the_limit_before_processing(authed, env):
    calls = []
    env.setattr(web, 'ask', lambda *a, **kw: calls.append(a) or iter(()))
    chunks = iter([b'{"unused":"', b'x' * (64 * 1024), b'","question":"q"}'])
    response = authed.post('/api/chat', content=chunks, headers={'Content-Type': 'application/json'})
    assert response.status_code == 413
    assert calls == []


def test_chat_bounds_waiters_and_keeps_waiting_past_thirty_seconds(lawbot, env):
    started, release = Event(), Event()
    calls = []

    def generate(app, question, *_args, **_kwargs):
        calls.append(question)
        if question == 'first':
            started.set()
            assert release.wait(5)
        yield 'done', {'text': question}

    env.setattr(web, 'chat_events', generate)
    app = web.create_app(lawbot, (USER, PW), dist=None)

    async def exercise():
        waiting = asyncio.Event()

        async def observed_app(scope, receive, send):
            async def observe(message):
                if web.WAITING.encode() in message.get('body', b''):
                    waiting.set()
                await send(message)

            await app(scope, receive, observe)

        transport = httpx.ASGITransport(app=observed_app)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
            assert (await login(client)).status_code == 200
            first = asyncio.create_task(chat(client, question='first'))
            second = None
            try:
                assert await asyncio.to_thread(started.wait, 2)
                second = asyncio.create_task(chat(client, question='second'))
                await asyncio.wait_for(waiting.wait(), 2)
                third = await asyncio.wait_for(chat(client, question='third'), 2)
                assert third.status_code == 503
                loop = asyncio.get_running_loop()
                real_clock = loop.time
                env.setattr(loop, 'time', lambda: real_clock() + 40)
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                release.set()
                assert events(await asyncio.wait_for(second, 2)) == [
                    ('status', {'text': web.WAITING}),
                    ('done', {'text': 'second'}),
                ]
            finally:
                release.set()
                await asyncio.wait_for(first, 2)
                if second is not None:
                    await asyncio.wait_for(second, 2)
            assert names(events(await chat(client, question='next'))) == ['done']

    asyncio.run(exercise())
    assert calls == ['first', 'second', 'next']


@pytest.mark.parametrize(
    ('closed_at', 'queue_full'),
    [(datetime(2026, 1, 1, 21, 30), True), (datetime(2026, 1, 2, 5, 59), False)],
)
def test_chat_model_hours_bypass_busy_slots(lawbot, env, tmp_path, closed_at, queue_full):
    started, release = Event(), Event()
    clock = datetime(2026, 1, 1, 21, 29)
    log = tmp_path / 'requests.jsonl'
    lawbot.settings = replace(
        lawbot.settings,
        request_log=log,
        model_hours=settings.ModelHours(time(6), time(21, 30)),
    )
    env.setattr(web, 'datetime', SimpleNamespace(now=lambda: clock))
    retrieve = service.retrieve

    def search(app, question, *args):
        if question == 'first':
            started.set()
            assert release.wait(5)
        return retrieve(app, question, *args)

    env.setattr(service, 'retrieve', search)
    app = web.create_app(lawbot, (USER, PW), dist=None)

    async def exercise():
        nonlocal clock
        waiting = asyncio.Event()

        async def observed_app(scope, receive, send):
            async def observe(message):
                if web.WAITING.encode() in message.get('body', b''):
                    waiting.set()
                await send(message)

            await app(scope, receive, observe)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=observed_app), base_url='http://testserver'
        ) as c:
            assert (await login(c)).status_code == 200
            first = asyncio.create_task(chat(c, question='first'))
            second = None
            try:
                assert await asyncio.to_thread(started.wait, 2)
                if queue_full:
                    second = asyncio.create_task(chat(c, question='second'))
                    await asyncio.wait_for(waiting.wait(), 2)
                clock = closed_at
                evs = events(await asyncio.wait_for(chat(c, question='off hours'), 2))
                assert not any(event == 'status' and data['text'] == web.WAITING for event, data in evs)
                assert evs[-1] == (
                    'error',
                    {
                        'kind': 'off_hours',
                        'message': '답변 서비스 운영 시간은 06:00–21:30입니다. 운영 시간에 다시 질문해 주세요.',
                    },
                )
                row = json.loads(log.read_text())
                assert (row['status'], row['error_type']) == ('error', 'off_hours')
                assert not any(row['call_counts'].values())
                if not queue_full:
                    clock = datetime(2026, 1, 2, 6, 0)
            finally:
                release.set()
                first_response = await asyncio.wait_for(first, 2)
                second_response = None if second is None else await asyncio.wait_for(second, 2)
            assert events(first_response)[-1][0] == 'done'
            if second_response is not None:
                assert events(second_response)[-1][0] == 'done'

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ('exc', 'kind', 'text'),
    [
        (RuntimeError('boom'), 'generation', '답변을 생성하지 못했습니다 (RuntimeError). 다시 질문해 주세요.'),
        (ModelServerTimeout('5초'), 'model_server_timeout', '모델 서버 응답이 없습니다'),
    ],
)
def test_chat_error_event(authed, env, exc, kind, text):
    env.setattr(FakeLLM, 'chunks', ['【결론】', exc])
    evs = events(chat(authed))
    assert evs[-1][0] == 'error' and 'done' not in names(evs)
    assert evs[-1][1]['kind'] == kind and evs[-1][1]['message'].startswith(text)


@pytest.mark.parametrize(
    'hours, expected', [('06:00-21:30', 'off_hours'), ('21:30-06:00', 'model_server'), (None, 'model_server')]
)
def test_chat_model_hours(lawbot, env, tmp_path, hours, expected):
    set_auth(env)
    env.setenv('LAWBOT_PORT', '27000')
    if hours is not None:
        env.setenv('LAWBOT_MODEL_HOURS', hours)
    log = tmp_path / 'requests.jsonl'
    env.setenv('LAWBOT_REQUEST_LOG', str(log))
    lawbot.settings = settings.load(web=True)
    env.setattr(web, 'datetime', SimpleNamespace(now=lambda: datetime(2026, 1, 1, 21, 30)))
    calls = []

    def classify(*args, **kwargs):
        calls.append('router')
        return '{"calculator":"none","kind":"lookup"}'

    def search(*args):
        calls.append('search')
        raise ConnectionError('not ready')

    env.setattr(FakeLLM, 'route_calculation', classify, raising=False)
    env.setattr(service, 'retrieve', search)
    env.setattr(FakeLLM, 'stream', lambda *args: pytest.fail('Unexpected generation'))

    with make_client(lawbot) as client:
        assert login(client).status_code == 200
        evs = events(chat(client, question='주 40시간 일하면 주휴수당은 얼마인가요?'))
    assert 'done' not in names(evs) and 'sources' not in names(evs)
    event, data = evs[-1]
    assert event == 'error' and data['kind'] == expected
    row = json.loads(log.read_text())
    assert (row['status'], row['error_type']) == ('error', expected)
    if expected == 'off_hours':
        assert data['message'] == '답변 서비스 운영 시간은 06:00–21:30입니다. 운영 시간에 다시 질문해 주세요.'
        assert calls == [] and not any(row['call_counts'].values())
    else:
        assert '모델 서버가 준비되지 않았습니다' in data['message']
        assert calls == ['router', 'search']


def test_chat_reloads_only_model_hours_on_file_change(lawbot, env, tmp_path, capsys):
    path = tmp_path / '.env'
    stamp = 1_700_000_000_000_000_000
    original_parse = envfile.parse
    parsed = []

    def parse(text, *args, **kwargs):
        parsed.append(text)
        return original_parse(text, *args, **kwargs)

    def set_hours(hours):
        nonlocal stamp
        path.write_text(
            f'LAWBOT_MODEL_HOURS={hours}\nLAWBOT_PW=synthetic-private-value\nignored invalid line\n',
            encoding='utf-8',
        )
        stamp += 1_000_000_000
        os.utime(path, ns=(stamp, stamp))

    def response(client):
        return events(chat(client))[-1]

    env.setattr(web, 'datetime', SimpleNamespace(now=lambda: datetime(2026, 1, 1, 12)))
    env.setattr(envfile, 'parse', parse)
    initial = settings.ModelHours(time(6), time(9))
    set_hours('06:00-09:00')
    with make_client(lawbot, model_hours=web._model_hours_reader(path, web._env_stamp(path), initial)) as client:
        assert login(client).status_code == 200
        assert '06:00–09:00' in response(client)[1]['message']
        assert parsed == []
        set_hours('13:00-22:00')
        assert '13:00–22:00' in response(client)[1]['message']
        assert '13:00–22:00' in response(client)[1]['message']
        assert [line.strip() for line in parsed] == ['LAWBOT_MODEL_HOURS=13:00-22:00']
        capsys.readouterr()
        set_hours('malformed-private-value')
        for _ in range(2):
            event, data = response(client)
            assert event == 'error' and data['kind'] == 'off_hours'
            assert '13:00–22:00' in data['message']
        warning = capsys.readouterr().out
        assert warning.count('LAWBOT_MODEL_HOURS') == 1 and 'malformed-private-value' not in warning
        assert len(parsed) == 2
        set_hours('00:00-23:59')
        assert response(client)[0] == 'done'


@pytest.mark.parametrize('assignment', ['LAWBOT_MODEL_HOURS: 00:00-23:59', 'export LAWBOT_MODEL_HOURS:00:00-23:59'])
def test_chat_keeps_previous_hours_on_invalid_assignment(lawbot, env, tmp_path, capsys, assignment):
    path = tmp_path / '.env'
    path.write_text('LAWBOT_MODEL_HOURS=06:00-21:30\n', encoding='utf-8')
    env.setattr(web, 'datetime', SimpleNamespace(now=lambda: datetime(2026, 1, 1, 23)))
    initial = settings.ModelHours(time(6), time(21, 30))
    with make_client(lawbot, model_hours=web._model_hours_reader(path, web._env_stamp(path), initial)) as client:
        assert login(client).status_code == 200
        path.write_text(assignment + '\n', encoding='utf-8')
        for _ in range(2):
            event, data = events(chat(client))[-1]
            assert event == 'error' and data['kind'] == 'off_hours'
            assert '06:00–21:30' in data['message']
    assert capsys.readouterr().out.count('LAWBOT_MODEL_HOURS') == 1


def test_chat_reloads_atomically_replaced_file_with_identical_mtime(lawbot, env, tmp_path):
    path = tmp_path / '.env'
    path.write_text(
        'LAWBOT_MODEL_HOURS=00:00-23:59\nexport LAWBOT_MODEL_HOURS=06:00-09:00 # latest hours\n',
        encoding='utf-8',
    )
    env.setattr(web, 'datetime', SimpleNamespace(now=lambda: datetime(2026, 1, 1, 12)))
    initial = settings.ModelHours(time(6), time(9))
    with make_client(lawbot, model_hours=web._model_hours_reader(path, web._env_stamp(path), initial)) as client:
        assert login(client).status_code == 200
        replacement = tmp_path / 'replacement'
        replacement.write_text(
            'LAWBOT_MODEL_HOURS=00:00-23:59\nexport LAWBOT_MODEL_HOURS=13:00-22:00 # latest hours\n',
            encoding='utf-8',
        )
        mtime = path.stat().st_mtime_ns
        os.utime(replacement, ns=(mtime, mtime))
        replacement.replace(path)
        event, data = events(chat(client))[-1]
        assert event == 'error' and data['kind'] == 'off_hours'
        assert '13:00–22:00' in data['message']


def test_chat_retries_a_transient_open_failure_without_repeating_warning(lawbot, env, tmp_path, capsys):
    path = tmp_path / '.env'
    path.write_text('LAWBOT_MODEL_HOURS=06:00-09:00\n', encoding='utf-8')
    env.setattr(web, 'datetime', SimpleNamespace(now=lambda: datetime(2026, 1, 1, 12)))
    initial = settings.ModelHours(time(6), time(9))
    with make_client(lawbot, model_hours=web._model_hours_reader(path, web._env_stamp(path), initial)) as client:
        assert login(client).status_code == 200
        path.write_text('LAWBOT_MODEL_HOURS=13:00-22:00 # wider window\n', encoding='utf-8')
        real_open = Path.open
        attempts = 0

        def temporarily_denied(self, *args, **kwargs):
            nonlocal attempts
            if self == path:
                attempts += 1
                if attempts <= 2:
                    raise PermissionError('private details')
            return real_open(self, *args, **kwargs)

        env.setattr(Path, 'open', temporarily_denied)
        for _ in range(2):
            event, data = events(chat(client))[-1]
            assert event == 'error' and data['kind'] == 'off_hours'
            assert '06:00–09:00' in data['message']
        event, data = events(chat(client))[-1]
        assert event == 'error' and data['kind'] == 'off_hours'
        assert '13:00–22:00' in data['message']
    warning = capsys.readouterr().out
    assert warning.count('LAWBOT_MODEL_HOURS') == 1 and 'private details' not in warning


@pytest.mark.parametrize('hours', ['06:00-09:00', ''])
def test_web_startup_keeps_process_model_hours_after_file_edit(lawbot, env, tmp_path, hours):
    path = tmp_path / '.env'
    path.write_text('LAWBOT_FEEDBACK=0\n', encoding='utf-8')
    set_auth(env, USER, PW)
    env.setenv('LAWBOT_ENV_FILE', str(path))
    env.setenv('LAWBOT_MODEL_HOURS', hours)
    env.setattr(web, 'datetime', SimpleNamespace(now=lambda: datetime(2026, 1, 1, 12)))
    env.setattr(web, 'require_build', lambda _: None)
    marker = tmp_path / 'last-use'
    env.setenv('LAWBOT_MODEL_USE_FILE', str(marker))

    def load_app(cfg):
        assert marker.read_bytes() == b''
        lawbot.settings = cfg
        return lawbot

    def run(app, **_):
        with TestClient(app) as client:
            assert login(client).status_code == 200
            path.write_text('LAWBOT_FEEDBACK=0\nLAWBOT_MODEL_HOURS=13:00-22:00\n', encoding='utf-8')
            event, data = events(chat(client))[-1]
            if hours:
                assert event == 'error' and data['kind'] == 'off_hours'
                assert '06:00–09:00' in data['message']
            else:
                assert event == 'done'

    env.setattr(web, 'load_app', load_app)
    env.setattr(web.uvicorn, 'run', run)
    web.main([])


def test_chat_config_error_is_reported_without_details(authed, env):
    def broken(*a, **kw):
        raise service.AskError('config', 'load', KeyError('secret-model-id'))
        yield

    env.setattr(web, 'ask', broken)
    evs = events(chat(authed))
    assert evs[-1] == ('error', {'kind': 'config', 'message': web.CONFIG_ERROR})
    assert 'secret-model-id' not in json.dumps(evs, ensure_ascii=False)


def test_hidden_tokens_still_yield_ticks(lawbot, env):
    """간결형은 결론 뒤 토큰(근거·설명)이 화면 글을 바꾸지 않는다: 그래도 토큰마다 TICK을 내야 연결 끊김을 확인할 수 있다"""
    env.setattr(
        FakeLLM,
        'chunks',
        ['【결론】\n예고해야 합니다.', '\n【근거 조문】\n', '근로기준법 제26조', '\n【설명】\n', '- 설명'],
    )
    evs = list(web.chat_events(lawbot, QUESTION))
    generate = [e for e, _ in evs if e in ('answer', 'status', 'stats', web.TICK)]
    assert generate.count(web.TICK) >= 3
    assert evs[-1][0] == 'done'


def test_event_format_keeps_korean_and_newlines():
    line = web.sse('answer', {'text': '한글\n\n줄'})
    assert line == 'event: answer\ndata: {"text": "한글\\n\\n줄"}\n\n'


# ---- 피드백 ----
@pytest.fixture
def fb_client(lawbot, tmp_path):
    fb = feedback.Feedback(tmp_path)
    with make_client(lawbot, fb=fb) as c:
        login(c)
        yield c, tmp_path


def saved(folder):
    return [json.loads(x) for f in sorted(folder.glob('feedback_*.jsonl')) for x in f.read_text().splitlines()]


def test_feedback_like_and_flag(fb_client):
    c, folder = fb_client
    cfg = c.get('/api/config').json()['feedback']
    assert cfg['enabled'] and [r['value'] for r in cfg['reasons']] == list(feedback.REASONS.values())
    done = events(chat(c))[-1][1]
    tid = done['turn_id']
    assert tid
    assert c.post('/api/feedback', json={'turn_id': tid, 'label': 'like'}).status_code == 200
    r = c.post('/api/feedback', json={'turn_id': tid, 'label': 'flag', 'reason': 'retrieval'})
    assert r.status_code == 200
    rows = saved(folder)
    assert [(x['label'], x['reason']) for x in rows] == [('like', None), ('flag', 'retrieval')]
    assert rows[0]['turn_id'] == tid and rows[0]['question'] == QUESTION
    assert rows[0]['answer_shown'] == done['text'] and rows[0]['model'] == 'pro'
    assert 'fmt' not in rows[0]
    assert set(rows[0]) >= {'hits', 'system', 'answer_raw', 'citations', 'timing', 'request_id', 'commit'}


@pytest.mark.parametrize(
    ('body', 'code'),
    [
        ({'turn_id': 'unknown', 'label': 'like'}, 404),
        ({'turn_id': None, 'label': 'like'}, 400),
        ({'label': 'like'}, 400),
        ({'turn_id': 'x', 'label': 'dislike'}, 400),
        ({'turn_id': 'x', 'label': 'flag', 'reason': '기타'}, 400),
    ],
)
def test_feedback_bad_requests(fb_client, body, code):
    c, folder = fb_client
    events(chat(c))
    assert c.post('/api/feedback', json=body).status_code == code
    assert saved(folder) == []


def test_feedback_other_session_cannot_label(lawbot, tmp_path):
    fb = feedback.Feedback(tmp_path)
    app = web.create_app(lawbot, (USER, PW), fb=fb)
    with TestClient(app) as a, TestClient(app) as b:
        login(a)
        login(b)
        tid = events(chat(a))[-1][1]['turn_id']
        assert b.post('/api/feedback', json={'turn_id': tid, 'label': 'like'}).status_code == 404
    assert saved(tmp_path) == []


def test_feedback_disabled(authed):
    assert authed.post('/api/feedback', json={'turn_id': 'x', 'label': 'like'}).status_code == 404


@pytest.mark.parametrize('db_failure', [False, True])
def test_feedback_http_sqlite_contract(lawbot, env, tmp_path, caplog, db_failure):
    from conftest import set_auth

    path = tmp_path / 'private' / 'lawbot.db'
    migrate.init(path)
    set_auth(env)
    env.setenv('LAWBOT_FEEDBACK', '1')
    env.setenv('LAWBOT_DB', str(path))
    env.setattr(feedback, 'DEFAULT_DIR', tmp_path / 'fallback')
    cfg = settings.load(web=True)

    def unexpected_check(*args, **kwargs):
        pytest.fail('The request revalidated the DB path')

    env.setattr(connection, 'check_private', unexpected_check)
    if db_failure:
        with connection.connect(path, write=True) as conn:
            conn.execute(
                "CREATE TRIGGER fail_feedback BEFORE INSERT ON feedbacks BEGIN SELECT RAISE(ABORT, 'test'); END"
            )
    with make_client(lawbot, fb=cfg.feedback) as c:
        assert login(c).status_code == 200
        done = events(chat(c))[-1][1]
        payload = {'turn_id': done['turn_id'], 'label': 'like'}
        assert done['text'] and done['turn_id']
        assert c.post('/api/feedback', json=payload | {'label': 'unknown'}).status_code == 400
        assert c.post('/api/feedback', json=payload | {'turn_id': 'unknown'}).status_code == 404
        response = c.post('/api/feedback', json=payload)
        if db_failure:
            assert response.status_code == 503
            with connection.connect(path, write=True) as conn:
                assert conn.execute('SELECT count(*) FROM feedbacks').fetchone() == (0,)
                conn.execute('DROP TRIGGER fail_feedback')
            response = c.post('/api/feedback', json=payload)
        assert response.status_code == 200 and response.json() == {'saved': True}
        assert c.post('/api/feedback', json=payload).json() == {'saved': False}

    with connection.connect(path) as conn:
        rows = conn.execute('SELECT turn_id, label FROM feedbacks').fetchall()
    assert rows == [(done['turn_id'], 'like')]
    assert not (tmp_path / 'fallback').exists()
    assert ('피드백을 쓰지 못했습니다' in caplog.text) is db_failure
    assert QUESTION not in caplog.text


def test_feedback_http_jsonl_write_failure_can_be_retried(lawbot, tmp_path):
    fb = feedback.Feedback(tmp_path)
    blocked = fb.path()
    blocked.mkdir()
    with make_client(lawbot, fb=fb) as client:
        assert login(client).status_code == 200
        turn_id = events(chat(client))[-1][1]['turn_id']
        payload = {'turn_id': turn_id, 'label': 'like'}
        assert client.post('/api/feedback', json=payload).status_code == 503
        blocked.rmdir()
        assert client.post('/api/feedback', json=payload).json() == {'saved': True}
        assert client.post('/api/feedback', json=payload).json() == {'saved': False}
    assert [row['turn_id'] for row in saved(tmp_path)] == [turn_id]


def test_feedback_requests_keep_click_order(lawbot, env, tmp_path):
    path = tmp_path / 'private' / 'lawbot.db'
    migrate.init(path)
    fb = feedback.Feedback(db=migrate.startup_path(str(path)))
    app = web.create_app(lawbot, (USER, PW), fb=fb, dist=None)
    started, release = Event(), Event()
    write = fb.write

    def delay_like(row):
        if row['label'] == 'like':
            started.set()
            assert release.wait(5), 'Timed out waiting to release the first write'
        write(row)

    env.setattr(fb, 'write', delay_like)
    env.setattr(
        feedback,
        'time',
        SimpleNamespace(monotonic=feedback.time.monotonic, strftime=lambda _: '2026-11-08T00:00:00+0000'),
    )

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
            assert (await login(client)).status_code == 200
            turn_id = events(await chat(client))[-1][1]['turn_id']
            first = asyncio.create_task(client.post('/api/feedback', json={'turn_id': turn_id, 'label': 'like'}))
            try:
                assert await asyncio.to_thread(started.wait, 5), 'The first write never started'
                second = asyncio.create_task(
                    client.post('/api/feedback', json={'turn_id': turn_id, 'label': 'cleared'})
                )
                assert (await asyncio.wait_for(client.get('/api/me'), timeout=2)).status_code == 200
                await asyncio.wait([second], timeout=1)
            finally:
                release.set()
            replies = await asyncio.wait_for(asyncio.gather(first, second), timeout=5)
            assert [reply.json() for reply in replies] == [{'saved': True}, {'saved': True}]

    asyncio.run(exercise())
    rows = feedback_store.read_records(path)
    assert [row['label'] for row in rows] == ['like', 'cleared']
    assert latest_rows(rows) == ([], 1)


# ---- 정적 파일 (SPA) ----
def test_spa_files_and_fallback(lawbot, tmp_path):
    (tmp_path / 'assets').mkdir()
    (tmp_path / 'index.html').write_text('<!doctype html><title>spa</title>', encoding='utf-8')
    (tmp_path / 'assets' / 'app.js').write_text('console.log(1)', encoding='utf-8')
    with make_client(lawbot, dist=tmp_path) as c:
        assert 'spa' in c.get('/').text  # 로그인 화면은 SPA가 그린다
        assert 'spa' in c.get('/some/page').text
        assert c.get('/assets/app.js').text == 'console.log(1)'
        assert c.get('/assets/none.js').status_code == 404
        assert c.get('/api/unknown').status_code == 404
        assert '[project]' not in c.get('/%2e%2e/pyproject.toml').text


def test_without_build_only_api(lawbot, tmp_path):
    with make_client(lawbot, dist=tmp_path / 'missing') as c:
        r = c.get('/')
        assert c.get('/api/me').status_code == 401
    assert r.status_code == 404 and 'npm run build' in r.text


# ---- 모듈 경계 ----
def test_view_and_settings_do_not_import_web_server(env):
    """화면 문구·설정 검사는 웹 서버(fastapi) 없이 (평가·배포 검사 명령도 씀)"""
    from conftest import set_auth

    set_auth(env)
    code = 'import sys, lawbot.view, lawbot.settings as s; s.load(web=True); print("fastapi" in sys.modules)'
    out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == 'False'


# ---- 화면 빌드 확인 (lawbot-app 시작 때) ----
def frontend(tmp_path):
    """작은 화면 소스 폴더와 그 지문으로 만든 dist (npm run build가 쓰는 build.json과 같은 형식)"""
    root = tmp_path / 'services/chatbot/frontend'
    shared = tmp_path / 'packages/lawbot-ui/src'
    shared.mkdir(parents=True)
    (shared / 'Modal.tsx').write_text('a', encoding='utf-8')
    (root / 'src' / 'components').mkdir(parents=True)
    for rel, text in {
        'src/main.tsx': 'main',
        'src/components/A.tsx': 'a',
        'index.html': '<html>',
        'package.json': '{}',
        'package-lock.json': '{}',
        'tsconfig.json': '{}',
        'vite.config.ts': 'cfg',
        'fingerprint.ts': 'fp',
    }.items():
        (root / rel).write_text(text, encoding='utf-8')
    dist = root / 'dist'
    dist.mkdir()
    (dist / 'index.html').write_text('<html>', encoding='utf-8')
    (dist / 'build.json').write_text(json.dumps({'source': web.source_fingerprint(tmp_path)}), encoding='utf-8')
    return root, dist


def test_build_matches_sources(tmp_path):
    root, dist = frontend(tmp_path)
    web.require_build(dist)  # 통과
    (root / 'src' / 'components' / 'A.tsx').write_text('changed', encoding='utf-8')
    with pytest.raises(RuntimeError, match='npm ci && npm run build'):
        web.require_build(dist)


def test_build_rejects_single_character_change_in_shared_ui(tmp_path):
    _, dist = frontend(tmp_path)
    web.require_build(dist)
    (tmp_path / 'packages/lawbot-ui/src/Modal.tsx').write_text('b', encoding='utf-8')
    with pytest.raises(RuntimeError, match='npm ci && npm run build'):
        web.require_build(dist)


def test_build_missing_or_unreadable(tmp_path):
    root, dist = frontend(tmp_path)
    (dist / 'build.json').write_text('not json', encoding='utf-8')
    with pytest.raises(RuntimeError, match='npm ci && npm run build'):
        web.require_build(dist)
    (dist / 'build.json').unlink()
    with pytest.raises(RuntimeError, match='npm ci && npm run build'):
        web.require_build(dist)
    with pytest.raises(RuntimeError, match='npm ci && npm run build'):
        web.require_build(tmp_path / 'none')


def test_fingerprint_ignores_files_outside_sources(tmp_path):
    root, dist = frontend(tmp_path)
    (root / 'node_modules').mkdir()
    (root / 'node_modules' / 'x.js').write_text('x', encoding='utf-8')
    (root / 'README.md').write_text('notes', encoding='utf-8')
    web.require_build(dist)
