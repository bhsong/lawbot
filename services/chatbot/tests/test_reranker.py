"""Reranker client (reranker.py: model server /v1/rerank scores -> ordering) and its wiring into service, app and check_deploy.

The scoring computation (small MLX Qwen3) is tested on the model server side.
"""

import json

import pytest

import lawbot.reranker as rr_mod
import lawbot.service as service
from chat_support import run
from fakes import FakeLLM, FakeRetriever, FakeServerClient
from lawbot import check_deploy, deploy
from lawbot.llm import build_prompt


def cands(n):
    return [
        {
            'law': '근로기준법',
            'article_id': f'제{i}조',
            'title': f'제목{i}',
            'score': 1 - i / 100,
            'doc': f'근로기준법 제{i}조(제목{i})\n본문 {i}',
        }
        for i in range(1, n + 1)
    ]


class ScoreClient:
    """Stand-in for ModelServerClient.rerank: fixed score per document, records the arguments."""

    def __init__(self, table=None):
        self.table, self.calls = table or {}, []

    def rerank(self, model, query, documents, instruction=None, timeout=None):
        self.calls.append((model, query, list(documents), instruction))
        return [self.table.get(d, 0.5) for d in documents]


def with_scores(table):
    return rr_mod.Reranker(ScoreClient(table), 'qwen3-reranker-4b')


# ---- Same task instruction as the experiment notebook ----
def test_task_matches_notebook():
    # task instruction copied verbatim from the reranker experiment (changing it breaks comparison with the Colab results)
    assert rr_mod.TASK == (
        'Given a Korean labor-law question, retrieve the statutory article that directly '
        'provides the legal basis for answering it.'
    )
    assert rr_mod.CANDIDATES == 10


def test_sends_documents_and_task_to_server():
    c = cands(3)
    r = with_scores({})
    r.rerank('질문', c, top_k=3)
    assert r.client.calls == [('qwen3-reranker-4b', '질문', [x['doc'] for x in c], rr_mod.TASK)]


# ---- Sort rules ----
def test_ten_candidates_return_three_sorted():
    c = cands(10)
    r = with_scores({x['doc']: s for x, s in zip(c, [0.1, 0.5, 0.2, 0.9, 0.3, 0.8, 0.05, 0.7, 0.4, 0.6])})
    out = r.rerank('질문', c, top_k=3)
    assert [h['article_id'] for h in out] == ['제4조', '제6조', '제8조']
    assert [h['rerank_score'] for h in out] == [0.9, 0.8, 0.7]
    assert [h['emb_rank'] for h in out] == [4, 6, 8]


def test_ties_keep_embedding_order():
    c = cands(5)
    r = with_scores({x['doc']: s for x, s in zip(c, [0.5, 1.0, 0.5, 1.0, 1.0])})
    assert [h['article_id'] for h in r.rerank('질문', c, top_k=3)] == ['제2조', '제4조', '제5조']
    r = with_scores({x['doc']: 0.5 for x in c})
    assert [h['article_id'] for h in r.rerank('질문', c, top_k=5)] == [x['article_id'] for x in c]


def test_few_candidates():
    c = cands(2)
    r = with_scores({c[0]['doc']: 0.1, c[1]['doc']: 0.9})
    assert [h['article_id'] for h in r.rerank('질문', c, top_k=3)] == ['제2조', '제1조']
    c = cands(3)
    r = with_scores({x['doc']: s for x, s in zip(c, [0.2, 0.3, 0.1])})
    assert [h['article_id'] for h in r.rerank('질문', c, top_k=3)] == ['제2조', '제1조', '제3조']


def test_metadata_preserved_and_input_untouched():
    c = cands(4)
    before = json.dumps(c, ensure_ascii=False)
    r = with_scores({x['doc']: s for x, s in zip(c, [0.1, 0.4, 0.3, 0.2])})
    out = r.rerank('질문', c, top_k=3)
    assert json.dumps(c, ensure_ascii=False) == before  # input dicts are not modified
    for h in out:
        orig = c[h['emb_rank'] - 1]
        assert {k: h[k] for k in orig} == orig  # article, law, title and embedding similarity unchanged
        assert set(h) - set(orig) == {'rerank_score', 'emb_rank'}


def test_invalid_inputs():
    r = with_scores({})
    for q, c, k in (
        ('', cands(3), 3),
        ('  ', cands(3), 3),
        (None, cands(3), 3),
        ('질문', [], 3),
        ('질문', [{'article_id': '제1조'}], 3),
        ('질문', ['문자열'], 3),
        ('질문', cands(3), 0),
        ('질문', cands(3), 2.5),
    ):
        with pytest.raises(ValueError):
            r.rerank(q, c, top_k=k)
    assert r.client.calls == []  # invalid input is never sent to the server


@pytest.mark.parametrize('bad', [float('nan'), 1.5, -0.1, None])
def test_bad_scores_raise(bad):
    c = cands(3)
    r = with_scores({c[1]['doc']: bad})
    with pytest.raises(RuntimeError, match='점수가 올바르지 않습니다'):
        r.rerank('질문', c)


# ---- Settings ----
def test_reranker_config(env):
    v4 = deploy.get_profile()
    assert deploy.reranker(v4) is None  # off by default
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    assert deploy.reranker(v4) == deploy.RerankerConfig('qwen3-reranker-4b', 10)
    env.setenv('LAWBOT_RERANK_MODEL', 'rr-8bit')
    env.setenv('LAWBOT_RERANKER_CANDIDATES', '20')
    assert deploy.reranker(v4) == deploy.RerankerConfig('rr-8bit', 20)
    env.setenv('LAWBOT_RERANKER_ENABLED', 'yes')
    with pytest.raises(ValueError, match='0 또는 1'):
        deploy.reranker(v4)


# ---- Question answering flow ----
class CandRetriever(FakeRetriever):
    """Return 10 v4-format candidates in embedding order and record the requested k."""

    def search(self, query, k=3):
        self.query = query
        self.ks = getattr(self, 'ks', []) + [k]
        return cands(10)[:k]


class FakeReranker:
    created = 0
    fail = None

    def __init__(self, client, model, candidates=10, timeout=None):
        FakeReranker.created += 1
        self.client, self.model, self.candidates, self.calls = client, model, candidates, []

    def rerank(self, question, candidates, top_k=3):  # assumes reranking reverses the embedding order
        if FakeReranker.fail:
            raise FakeReranker.fail
        self.calls.append((question, [c['article_id'] for c in candidates], top_k))
        rev = list(reversed(candidates))
        return [c | {'rerank_score': 1 - i / 10, 'emb_rank': len(candidates) - i} for i, c in enumerate(rev[:top_k])]


def v4_app(env, tmp_path, enabled, **extra):
    FakeRetriever.created = FakeLLM.created = FakeReranker.created = 0
    FakeReranker.fail = None
    FakeLLM.chunks = ['【결론】', '예고해야', ' 합니다.']
    env.setattr(service, 'Retriever', CandRetriever)
    env.setattr(service, 'LLM', FakeLLM)
    env.setattr(service, 'Reranker', FakeReranker)
    env.setenv('LAWBOT_RERANKER_ENABLED', '1' if enabled else '0')
    for k, v in extra.items():
        env.setenv(k, v)
    return service.load_app()


def test_disabled_is_embedding_top3(env, tmp_path):
    a = v4_app(env, tmp_path, enabled=False)
    assert a.reranker is None and FakeReranker.created == 0  # no reranker is created when it is off
    *_, (stage, hits, raw, st) = service.ask(a, '해고 예고?')
    assert stage == 'done' and a.retriever.ks == [3]
    assert hits == cands(3)  # existing hits unchanged (no keys added)
    assert a.llm.args == ('해고 예고?', cands(3))
    assert 'rerank' not in st


def test_disabled_passes_search_hits_unchanged(env):
    # with the reranker off (the default), hits go to the answer model as is
    FakeReranker.created = 0
    FakeLLM.chunks = ['【결론】', '예고해야', ' 합니다.']
    env.setattr(service, 'Retriever', FakeRetriever)
    env.setattr(service, 'LLM', FakeLLM)
    env.setattr(service, 'Reranker', FakeReranker)
    a = service.load_app()
    from fakes import HITS

    *_, (_, hits, _, st) = service.ask(a, '질문')
    assert a.reranker is None and FakeReranker.created == 0 and hits == HITS and 'rerank' not in st


def test_enabled_reranks_top10_to_top3(env, tmp_path, capsys):
    a = v4_app(env, tmp_path, enabled=True)
    assert FakeReranker.created == 1 and a.reranker.model == 'qwen3-reranker-4b'
    assert isinstance(a.reranker.client, FakeServerClient)  # same model server as embedding
    *_, (stage, hits, raw, st) = service.ask(a, '해고 예고?')
    assert a.retriever.ks == [10]
    assert a.reranker.calls == [('해고 예고?', [f'제{i}조' for i in range(1, 11)], 3)]
    assert [h['article_id'] for h in hits] == ['제10조', '제9조', '제8조']  # ordered by rerank score
    assert a.llm.args == ('해고 예고?', hits)  # only the final 3 go to the answer model
    assert st['search'] >= 0 and st['rerank'] >= 0
    assert '리랭킹' in capsys.readouterr().out  # per-stage timing log


def test_reranker_loaded_once(env, tmp_path):
    a = v4_app(env, tmp_path, enabled=True)
    for _ in range(3):
        run(a, '질문')
    assert FakeReranker.created == 1 and len(a.reranker.calls) == 3


def test_enabled_candidates_env(env, tmp_path):
    a = v4_app(env, tmp_path, enabled=True, LAWBOT_RERANKER_CANDIDATES='5')
    list(service.ask(a, '질문'))
    assert a.retriever.ks == [5]
    with pytest.raises(ValueError, match='3 이상'):
        v4_app(env, tmp_path, enabled=True, LAWBOT_RERANKER_CANDIDATES='2')


def test_enabled_refuses_before_loading(env, tmp_path, model_server):
    env.setattr(service, 'Retriever', CandRetriever)
    env.setattr(service, 'LLM', FakeLLM)
    env.setattr(service, 'Reranker', FakeReranker)
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    FakeRetriever.created = FakeLLM.created = FakeReranker.created = 0
    p = deploy.get_profile()
    model_server.available = [{'id': p.emb_model, 'type': 'embedding'}]
    with pytest.raises(RuntimeError) as exc:
        service.load_app()
    assert deploy.reranker(p).model in str(exc.value)
    assert FakeRetriever.created == FakeLLM.created == FakeReranker.created == 0


def test_reranker_failure_is_not_hidden(env, tmp_path, capsys):
    # Fail instead of silently using embedding rank; do not log the server's message.
    a = v4_app(env, tmp_path, enabled=True)
    FakeReranker.fail = RuntimeError('리랭커 점수가 올바르지 않습니다')
    r = run(a, '질문')
    assert r.error.startswith('조문 순위를 매기지 못했습니다') and r.kind == 'rerank'
    captured = capsys.readouterr()
    assert 'RuntimeError' in captured.out and '점수가 올바르지' not in captured.out + captured.err
    assert FakeLLM.created == 0


def test_chat_shows_rerank_info(env, tmp_path):
    a = v4_app(env, tmp_path, enabled=True)
    cite = '\n\n【근거 조문】\n근로기준법 제10조'
    env.setattr(FakeLLM, 'chunks', [*FakeLLM.chunks, cite])
    r = run(a, '해고 예고?')
    text, src, stats = r.text, r.src, r.stats
    assert text == '예고해야 합니다.\n\n근거: 근로기준법 제10조(제목10)'
    assert src.index('제10조') < src.index('제9조') < src.index('제8조')
    assert '근로기준법 제10조 제목10 · 유사도 0.900 · 리랭커 1.000 (임베딩 10위)' in src
    assert '리랭킹' in stats and stats.index('검색') < stats.index('리랭킹')
    off = v4_app(env, tmp_path, enabled=False)
    r = run(off, '해고 예고?')
    src, stats = r.src, r.stats
    assert '리랭커' not in src and '리랭킹' not in stats


def test_prompt_format_unchanged_by_rerank_keys():
    # keys added by the reranker (rerank_score, emb_rank) do not affect the answer model's [참고 조문]
    hits = cands(3)
    tagged = [h | {'rerank_score': 0.9, 'emb_rank': 7} for h in hits]
    assert build_prompt(tagged, '질문') == build_prompt(hits, '질문')


# ---- Deploy check (reranker folders are checked by lawbot_model_server.check on the model server) ----
def test_check_deploy_reranker(env, model_server):
    p = deploy.get_profile()
    model_server.available = [{'id': p.emb_model, 'type': 'embedding'}]
    out = []
    check_deploy.check_model_server(p, out)
    assert not any(level == 'FAIL' for level, _ in out)

    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    out = []
    check_deploy.check_model_server(p, out)
    assert any(level == 'FAIL' and deploy.reranker(p).model in message for level, message in out)

    env.setenv('LAWBOT_RERANKER_CANDIDATES', '2')
    out = []
    check_deploy.check_reranker(p, out)
    assert any(level == 'FAIL' for level, _ in out)
