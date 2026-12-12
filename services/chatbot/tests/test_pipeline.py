"""Retrieval (Retriever), generation (LLM: openai SDK stream -> response) and web app (app) flow tests.

A fake encoder and a fake OpenAI client (with the SDK's real response types) replace the model server; no
network needed.
"""

import subprocess
import sys
import types

import httpx
import numpy as np
import openai
import pandas as pd
import pytest
from openai.types.chat import ChatCompletionChunk

import lawbot.retriever as retriever_mod
import lawbot.service as service
from chat_support import run
from conftest import set_auth
from fakes import HITS, FakeLLM, FakeRetriever
from lawbot.api_client import ModelLoadError, ModelServerError
from lawbot.llm import LLM, build_prompt
from lawbot.paths import V4_ARTICLES

SYSTEM = '테스트 4항목 system'


# ---- Retrieval ----
class FakeEncoder:
    """Stand-in for api_client.Embedder: bag-of-characters hash; more shared characters means higher similarity."""

    calls = []

    def encode(self, texts, input_type='document', max_seq_length=None):
        FakeEncoder.calls.append((len(texts), input_type, max_seq_length))
        v = np.zeros((len(texts), 512), np.float32)
        for i, t in enumerate(texts):
            for ch in t:
                v[i, ord(ch) % 512] += 1
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


@pytest.fixture
def retriever(env):
    FakeEncoder.calls = []
    return retriever_mod.Retriever(FakeEncoder(), V4_ARTICLES, 2304)


def test_retriever_indexes_only_current_articles(retriever):
    law = pd.read_csv(V4_ARTICLES, encoding='utf-8-sig')
    live = law[law['deleted'] == 0]
    assert len(retriever.ids) == 415 == len(retriever.docs)
    assert set(zip(retriever.laws, retriever.ids)) == set(zip(live['law'], live['article_no']))
    assert retriever.D.shape == (415, 512)
    assert FakeEncoder.calls == [(415, 'document', 2304)]  # one article list at once (no query prompt)


def test_search_returns_top_k_sorted(retriever):
    hits = retriever.search('수습 기간에도 해고 예고를 해야 하나요?', k=3)
    assert len(hits) == 3
    assert [set(h) for h in hits] == [{'article_id', 'title', 'doc', 'score', 'law'}] * 3
    scores = [h['score'] for h in hits]
    assert scores == sorted(scores, reverse=True)
    assert len({(h['law'], h['article_id']) for h in hits}) == 3
    for h in hits:
        assert h['doc'].startswith(f'{h["law"]} {h["article_id"]}({h["title"]})\n')
    # questions use the query prompt and the same max_seq as articles
    assert FakeEncoder.calls[-1] == (1, 'query', 2304)


def test_search_finds_exact_article(retriever):
    i = list(zip(retriever.laws, retriever.ids)).index(('근로기준법', '제26조'))
    top = retriever.search(retriever.docs[i], k=1)[0]
    assert (top['law'], top['article_id']) == ('근로기준법', '제26조')


def test_search_unrelated_query_still_returns_k(retriever):
    # retrieval always returns k results; the sLLM decides whether the basis is insufficient (refusal)
    assert len(retriever.search('', k=3)) == 3
    assert len(retriever.search('오늘 점심 메뉴 추천해줘', k=5)) == 5


def test_rank_all_is_full_ranking(retriever):
    rank = retriever.rank_all(['연차 유급휴가', '최저임금'])
    assert rank.shape == (2, 415)
    assert all(sorted(r) == list(range(415)) for r in rank)


# ---- Generation ----
def chunk(content=None, finish=None, usage=None, timings=None, role=False):
    """SDK objects equal to the SSE chunks the model server sends."""
    delta = ({'role': 'assistant'} if role else {}) | ({'content': content} if content is not None else {})
    d = {
        'id': 'chatcmpl-x',
        'object': 'chat.completion.chunk',
        'created': 0,
        'model': 'm',
        'choices': [] if usage else [{'index': 0, 'delta': delta, 'finish_reason': finish}],
    }
    if usage:
        d['usage'] = {'prompt_tokens': usage[0], 'completion_tokens': usage[1], 'total_tokens': sum(usage)}
    if timings:
        d['timings'] = timings
    return ChatCompletionChunk.model_validate(d)


SERVER_CHUNKS = [
    chunk('【결론】', role=True),
    chunk('답'),
    chunk(finish='length', timings={'prompt_tps': 100.0, 'generation_tps': 20.0, 'peak_memory_gb': 1.5}),
    chunk(usage=(11, 2)),
]


class FakeStream:
    def __init__(self, items):
        self.items, self.closed = items, False

    def __iter__(self):
        for x in self.items:
            if isinstance(x, Exception):
                raise x
            yield x

    def close(self):
        self.closed = True


class FakeClient:
    """Stand-in for openai.OpenAI: records chat.completions.create arguments and returns a FakeStream."""

    def __init__(self, items=SERVER_CHUNKS, error=None):
        self.calls, self.items, self.error, self.streams = [], items, error, []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        self.streams.append(FakeStream(self.items))
        return self.streams[-1]


def test_llm_request_and_responses():
    c = FakeClient()
    m = LLM('qwen3.8-27b-4bit', client=c, system=SYSTEM)
    hits = HITS
    out = list(m.stream('해고 예고?', hits))
    assert ''.join(r.text for r in out) == '【결론】답' and [r.text for r in out] == ['【결론】', '답', '']
    last = out[-1]  # measurements come in the last response (read by service.ask)
    assert (last.prompt_tokens, last.generation_tokens, last.finish_reason) == (11, 2, 'length')
    assert (last.prompt_tps, last.generation_tps, last.peak_memory) == (100.0, 20.0, 1.5)
    # token responses are yielded as soon as they arrive (first-token time preserved)
    assert out[0].generation_tps is None
    assert c.calls[0] == {
        'model': 'qwen3.8-27b-4bit',
        'messages': [
            {'role': 'system', 'content': SYSTEM},
            {'role': 'user', 'content': build_prompt(HITS, '해고 예고?')},
        ],
        'max_tokens': 1024,
        'temperature': 0,
        'stream': True,
        'stream_options': {'include_usage': True},
    }
    assert c.streams[0].closed


def test_llm_prompt_and_system():
    # the profile's system string and context articles with law names; amendment markers removed
    c = FakeClient()
    m = LLM('m', client=c, system='V4 SYSTEM')
    hits = [
        {
            'law': '최저임금법',
            'article_id': '제6조',
            'title': '최저임금의 효력',
            'doc': '최저임금법 제6조(최저임금의 효력)\n① 사용자는 지급하여야 한다. <개정 2020.5.26>',
        }
    ]
    list(m.stream('최저임금?', hits))
    messages = c.calls[-1]['messages']
    assert messages[0] == {'role': 'system', 'content': 'V4 SYSTEM'}
    assert messages[1]['content'] == (
        '[참고 조문]\n[1] 최저임금법 제6조(최저임금의 효력)\n① 사용자는 지급하여야 한다.\n\n[질문]\n최저임금?'
    )
    assert messages[1]['content'] == build_prompt(hits, '최저임금?')


def test_llm_system_override():
    c = FakeClient()
    m = LLM('m', client=c, system=SYSTEM)
    list(m.stream('질문', HITS[:1], system='4항목 SYSTEM'))
    assert c.calls[-1]['messages'][0] == {'role': 'system', 'content': '4항목 SYSTEM'}
    list(m.stream('질문', HITS[:1]))
    # the next request uses the default system prompt
    assert c.calls[-1]['messages'][0] == {'role': 'system', 'content': SYSTEM}


def test_llm_closing_stops_stream():
    # stop button: closing the generator closes the SDK stream (HTTP connection), so the server stops generating
    c = FakeClient([chunk('a', role=True)] + [chunk('b')] * 100)
    g = LLM('m', client=c, system=SYSTEM).stream('질문', HITS[:1])
    next(g)
    g.close()
    assert c.streams[0].closed


def test_llm_no_content_still_yields_one():
    out = list(
        LLM('m', client=FakeClient([chunk(finish='stop'), chunk(usage=(5, 0))]), system=SYSTEM).stream('q', HITS[:1])
    )
    assert len(out) == 1 and out[0].text == '' and out[0].finish_reason == 'stop'


@pytest.mark.parametrize('items', [[], [chunk('partial')], [chunk('partial'), chunk(usage=(5, 1))]])
def test_llm_rejects_stream_without_finish_reason(items):
    client = FakeClient(items)
    with pytest.raises(RuntimeError, match='finish_reason'):
        list(LLM('m', client=client, system=SYSTEM).stream('q', HITS[:1]))
    assert client.streams[0].closed


def test_unfinished_stream_does_not_remember_turn(env):
    env.setattr(service, 'Retriever', FakeRetriever)
    app = service.load_app()
    llm = LLM('m', client=FakeClient([chunk('partial')]), system=SYSTEM)
    env.setattr(app, 'make_llm', lambda: llm)
    remembered = []
    result = run(app, '해고 예고?', remember=remembered.append)
    assert result.kind == 'generation'
    assert result.done is None
    assert remembered == []


def test_llm_keeps_reasoning_separate_from_answer():
    reasoning = chunk()
    reasoning.choices[0].delta.model_extra['reasoning'] = 'private reasoning'
    out = list(
        LLM(
            'm',
            client=FakeClient([reasoning, chunk('answer'), chunk(finish='stop'), chunk(usage=(7, 3))]),
            system=SYSTEM,
        ).stream('q', HITS[:1])
    )
    assert ''.join(item.text for item in out) == 'answer'
    assert ''.join(item.reasoning or '' for item in out) == 'private reasoning'
    assert (out[-1].prompt_tokens, out[-1].generation_tokens) == (7, 3)


def test_llm_connect_timeout_is_connection_error():
    error = openai.APITimeoutError(request=REQ)
    error.__cause__ = httpx.ConnectTimeout('unreachable', request=REQ)
    with pytest.raises(ConnectionError):
        list(LLM('m', client=FakeClient(error=error), system=SYSTEM).stream('q', HITS[:1]))


REQ = httpx.Request('POST', 'http://127.0.0.1:9/v1/chat/completions')


def status_error(status, body):
    return openai.APIStatusError('x', response=httpx.Response(status, request=REQ, json=body), body=body.get('error'))


@pytest.mark.parametrize(
    'error,kind,match',
    [
        (openai.APIConnectionError(request=REQ), ConnectionError, '연결할 수 없습니다'),
        (
            status_error(
                500, {'error': {'message': '모델 폴더 없음', 'type': 'model_load_error', 'code': 'FileNotFoundError'}}
            ),
            ModelLoadError,
            '모델 폴더 없음',
        ),
        (status_error(401, {'error': {'message': 'x', 'type': 'authentication_error'}}), ModelServerError, 'API_KEY'),
        (
            status_error(
                404, {'error': {'message': '없는 모델', 'type': 'invalid_request_error', 'code': 'model_not_found'}}
            ),
            ModelServerError,
            '없는 모델',
        ),
    ],
)
def test_llm_errors_before_stream(error, kind, match):
    with pytest.raises(kind, match=match):
        list(LLM('m', client=FakeClient(error=error), system=SYSTEM).stream('q', HITS[:1]))


def test_llm_timeouts_are_model_server_timeout():
    from lawbot.api_client import ModelServerTimeout

    with pytest.raises(ModelServerTimeout):  # before the first response (timeout wrapped by the SDK)
        list(
            LLM('m', client=FakeClient(error=openai.APITimeoutError(request=REQ)), system=SYSTEM).stream('q', HITS[:1])
        )
    c = FakeClient([chunk('【결론】', role=True), httpx.ReadTimeout('slow', request=REQ)])
    g = LLM('m', client=c, system=SYSTEM).stream('q', HITS[:1])
    assert next(g).text == '【결론】'
    with pytest.raises(ModelServerTimeout):  # during the stream (raw httpx exception)
        next(g)
    assert c.streams[0].closed


def test_llm_error_mid_stream():
    err = openai.APIError('생성 실패', request=REQ, body={'message': '생성 실패'})
    c = FakeClient([chunk('【결론】', role=True), err])
    g = LLM('m', client=c, system=SYSTEM).stream('q', HITS[:1])
    assert next(g).text == '【결론】'
    with pytest.raises(RuntimeError, match='생성 오류: 생성 실패'):
        next(g)
    assert c.streams[0].closed


# ---- Question answering flow (service) ----
@pytest.fixture
def fake_models(env):
    FakeRetriever.created = FakeLLM.created = 0
    FakeLLM.chunks = ['【결론】', '예고해야', ' 합니다.']
    env.setattr(service, 'Retriever', FakeRetriever)
    env.setattr(service, 'LLM', FakeLLM)


def test_service_does_not_import_web_server():
    # the core flow is independent of the UI: evaluation scripts must be able to use it without the web server (fastapi)
    code = 'import sys, lawbot.service; print("fastapi" in sys.modules)'
    out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == 'False'


# ---- Web app (lawbot.web) ----
@pytest.fixture
def web(env, fake_models):
    """lawbot.web with fake models; uvicorn.run only records its settings instead of running a server."""
    import lawbot.web as web

    env.setattr(web, 'launched', [], raising=False)  # removed when the test ends
    env.setattr(web.uvicorn, 'run', lambda api, **kw: web.launched.append((api, kw)))
    return web


def test_import_does_not_check_auth_or_load_models(tmp_path):
    code = """
import socket
import uvicorn
from lawbot import envfile, service, settings

def unexpected(*args, **kwargs):
    raise AssertionError('Unexpected side effect while importing lawbot.web')

envfile.load = service.load_app = settings.load = uvicorn.run = socket.socket.connect = unexpected
import lawbot.web
"""
    subprocess.run([sys.executable, '-B', '-c', code], cwd=tmp_path, check=True, capture_output=True, text=True)


def test_create_app_with_fakes_needs_no_auth_check(web):
    lawbot = service.load_app()
    FakeRetriever.created = FakeLLM.created = 0
    web.create_app(lawbot, ('u', 'p'))
    assert FakeRetriever.created == 0 and FakeLLM.created == 0  # no models are created besides the objects passed in
    assert web.launched == []


def test_app_refuses_to_start_without_auth_before_loading_models(web, env):
    env.setattr(web, 'require_build', lambda dist: None)
    with pytest.raises(RuntimeError, match='LAWBOT_USER'):
        web.main([])
    assert FakeRetriever.created == 0 and FakeLLM.created == 0
    assert web.launched == []


def test_app_launches_local_only(web, env):
    set_auth(env)
    env.setattr(web, 'require_build', lambda dist: None)
    for k, v in (('GRADIO_SERVER_NAME', '0.0.0.0'), ('UVICORN_HOST', '0.0.0.0'), ('UVICORN_PORT', '80')):
        env.setenv(k, v)  # environment variables that change the address are ignored
    web.main([])
    [(api, launched)] = web.launched
    assert launched == {'host': '127.0.0.1', 'port': 7860, 'log_level': 'warning'}
    # one retriever; the answer model client is created on the first question
    assert FakeRetriever.created == 1 and FakeLLM.created == 0


def test_app_loads_models_via_service(web, env):
    # main passes the retriever and model built by service.load_app (honoring LAWBOT_PRO_MODEL) to the API
    set_auth(env)
    env.setattr(web, 'require_build', lambda dist: None)
    env.setenv('LAWBOT_PRO_MODEL', 'lawbot-pro-8bit')
    create, apps = web.create_app, []
    env.setattr(web, 'create_app', lambda a, *rest, **kwargs: apps.append(a) or create(a, *rest, **kwargs))
    web.main([])
    [a] = apps
    assert isinstance(a.retriever, FakeRetriever)
    assert a.llm.path == 'lawbot-pro-8bit'  # first argument of FakeLLM = API model id
    assert len(web.launched) == 1


def test_chat_streams_answer_with_sources(web, env):
    cite = '\n\n【근거 조문】\n근로기준법 제26조'
    env.setattr(FakeLLM, 'chunks', [*FakeLLM.chunks, cite])
    lawbot = service.load_app()
    r = run(lawbot, '수습 기간에도 해고 예고?')
    # first the progress message, then articles, then the concise conclusion grows, and finally the actually cited basis lines are added
    assert r.events[0] == ('status', {'text': '⏳ 조문 검색 중…'})
    assert [d['text'] for e, d in r.events if e == 'answer'] == ['예고해야', '예고해야 합니다.']
    assert r.done['text'] == '예고해야 합니다.\n\n근거: 근로기준법 제26조(해고의 예고)'
    first, final = [d for e, d in r.events if e == 'sources']
    assert first['groups'][0]['label'] is None and final['groups'][0]['label'] == '✅ 답변에서 인용한 조문'
    assert '근로기준법 제26조 해고의 예고 · 유사도 0.912' in r.src
    assert '30일 전에 예고' in r.src
    assert r.src.count('제26조 해고의 예고') == 1  # the first line of the article text (title line) is not shown twice
    assert lawbot.retriever.query == '수습 기간에도 해고 예고?'
    assert lawbot.llm.args == ('수습 기간에도 해고 예고?', HITS)
    assert r.stats.startswith('Lawbot Pro · 검색') and '완료' in r.stats


def test_chat_generation_failure_is_not_hidden(web, capsys):
    # A server error can contain a reflected prompt; log metadata only.
    FakeLLM.chunks = ['【결론】', RuntimeError('generation failed')]
    r = run(service.load_app(), '질문')
    assert r.error.startswith('답변을 생성하지 못했습니다') and r.done is None
    captured = capsys.readouterr()
    assert 'RuntimeError' in captured.out and 'generation' in captured.out
    assert 'generation failed' not in captured.out + captured.err
