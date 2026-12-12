"""Decree (enforcement decree and rule) attachment; no model files needed.

Checks that the filter matches the val experiment (same1+other0.9 rule, saved fp16 scores and contexts), that
configurations with attachment off and Fast are unchanged, and the 812-article retriever, citation checks, UI
and evaluation paths.
"""

import dataclasses
import json
import types

import numpy as np
import pandas as pd
import pytest

import lawbot.retriever as retriever_mod
import lawbot.service as service
import lawbot_tools.eval_v4 as ev
from lawbot import answer_format, citation, decree, deploy, manifest, view, web
from lawbot.llm import build_prompt
from lawbot.paths import DATA, V4_ARTICLES, V4_DECREE_ARTICLES

E = dict(encoding='utf-8-sig')
DIR = DATA / 'decree_exp'


# ---- 1. Filter: reproduce experiment values from saved fp16 scores ----
def load_articles():
    """The 812-article table (experiment candidate number j = row index here); checks the order matches the experiment's token count file."""
    art = pd.read_csv(V4_DECREE_ARTICLES, **E)
    art = art[art.deleted == 0].reset_index(drop=True)
    tok = pd.read_csv(DIR / 'doc_tokens.csv', **E)
    assert len(art) == 812 and (art.article_id.values == tok.article_id.values).all(), '조문 순서 불일치'
    return art


def article_table():
    """Article dicts for the experiment (eval_decree) prompt: the Retriever.search format, keyed by '법령명 제N조'."""
    a = pd.read_csv(V4_DECREE_ARTICLES, **E)
    a = a[a['deleted'] == 0]
    return {
        r.article_id: {
            'article_id': r.article_no,
            'title': r.title,
            'law': r.law,
            'score': 0.0,
            'doc': f'{r.law} {r.article_no}({r.title})\n{r.text}',
        }
        for r in a.itertuples()
    }


@pytest.fixture(scope='module')
def exp():
    """(article table, 444 decree val questions, 1,110 law val questions): (law candidates, decree candidates) per question, in Colab embedding order with fp16 scores."""
    art = load_articles()
    qa, sp = pd.read_csv(DIR / 'qa_decree_v4.csv', **E), pd.read_csv(DIR / 'split_decree_v4.csv', **E)
    dv = qa.merge(sp[['id', 'split_emb']], on='id', validate='one_to_one')
    dv = dv[dv.split_emb == 'val'].reset_index(drop=True)
    rp = pd.read_csv(DIR / 'rr_per_question.csv', **E)

    def load(scores, n, npz):
        sc = {(int(q), int(j)): float(x) for q, j, x in pd.read_csv(DIR / scores).itertuples(index=False)}
        z = np.load(DIR / npz)
        return [
            ([(int(j), sc[(q, int(j))]) for j in z['T_law'][q]], [(int(j), sc[(q, int(j))]) for j in z['T_dec'][q]])
            for q in range(n)
        ]

    return (
        art,
        dv,
        load('dq_rr_scores.csv', len(dv), 'dq_candidates.npz'),
        rp,
        load('rr_scores.csv', len(rp), 'rr_candidates.npz'),
    )


def webapp_attach(art, law, dec, tau=0.9, k=2):
    """In web app order: law candidates (embedding order) -> rank_order -> top law; decree candidates (embedding order) -> decree.attach.

    Returns (indices of the law top 3, indices attached).
    """
    parent = art.parent_law.values
    law_order = [law[i][0] for i in decree.rank_order([s for _, s in law])]
    cands = [{'j': j, 'rerank_score': s, 'emb_rank': r, 'parent_law': parent[j]} for r, (j, s) in enumerate(dec, 1)]
    # independent of input order
    return law_order[:3], [c['j'] for c in decree.attach(cands[::-1], parent[law_order[0]], tau, k)]


@pytest.mark.dataset
def test_filter_reproduces_val_numbers(exp):
    art, dv, dc, rp, lc = exp
    idx = {a: i for i, a in enumerate(art.article_id)}
    parent = art.parent_law.values
    hit = [idx[g] in webapp_attach(art, a, b)[1] for g, (a, b) in zip(dv.article_id, dc)]
    assert len(hit) == 444 and round(np.mean(hit), 3) == 0.921
    att = [webapp_attach(art, a, b)[1] for a, b in lc]
    other = sum(parent[j] != parent[idx[g]] for g, js in zip(rp.gold, att) for j in js)
    assert len(att) == 1110 and round(other / sum(map(len, att)), 3) == 0.055


@pytest.mark.dataset
def test_filter_matches_saved_contexts(exp):
    art, dv, dc, rp, lc = exp
    aid = art.article_id.values
    ctx = lambda law, dec: '|'.join(aid[j] for j in webapp_attach(art, law, dec)[0] + webapp_attach(art, law, dec)[1])
    pos = {q: i for i, q in enumerate(dv.id)}
    d = pd.read_csv(DATA / 'v4' / 'decree_ctx_dq_val200.csv', dtype=str, **E)
    assert len(d) == 200 and [ctx(*dc[pos[q]]) for q in d.id] == d.ctx_o09.tolist()
    pos = {q: i for i, q in enumerate(rp.id)}
    v = pd.read_csv(DATA / 'v4' / 'decree_ctx_val200_rules.csv', dtype=str, **E)
    assert len(v) == 200 and [ctx(*lc[pos[q]]) for q in v.id] == v.ctx_o09.tolist()


# ---- 2. Ties and no passes ----
def test_attach_ties_and_empty():
    c = [
        {'a': 'x', 'rerank_score': 0.95, 'emb_rank': 3, 'parent_law': 'B'},
        {'a': 'y', 'rerank_score': 0.95, 'emb_rank': 1, 'parent_law': 'B'},
        {'a': 'z', 'rerank_score': 0.2, 'emb_rank': 2, 'parent_law': 'A'},
        {'a': 'w', 'rerank_score': 0.5, 'emb_rank': 4, 'parent_law': 'C'},
    ]
    assert [h['a'] for h in decree.attach(c, 'A', 0.9, 2)] == ['y', 'x']  # ties go to the better embedding rank
    assert [h['a'] for h in decree.attach(c, 'A', 0.9, 3)] == ['y', 'x', 'z']  # the same law passes regardless of score
    assert [h['a'] for h in decree.attach(c, 'A', 0.99, 2)] == ['z']
    assert decree.attach(c, 'D', 0.99, 2) == [] and decree.attach([], 'A', 0.9, 2) == []
    assert decree.rank_order([0.5, 0.9, 0.5]) == [1, 0, 2]


# ---- 3. Retriever: law embeddings unchanged, decrees separately at 3,072 ----
class Encoder:
    """Stand-in for api_client.Embedder: records (document list, max_seq, 'query' or None)."""

    calls = []

    def encode(self, texts, input_type='document', max_seq_length=None):
        Encoder.calls.append((list(texts), max_seq_length, 'query' if input_type == 'query' else None))
        v = np.zeros((len(texts), 64), np.float32)
        for i, t in enumerate(texts):
            for ch in t:
                v[i, ord(ch) % 64] += 1
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


@pytest.fixture
def enc(env):
    Encoder.calls = []
    return Encoder()


def test_retriever_law_encoding_unchanged(enc):
    off = retriever_mod.Retriever(enc, law_csv=V4_ARTICLES, max_seq_length=2304)
    off_calls, Encoder.calls = Encoder.calls, []
    on = retriever_mod.Retriever(enc, law_csv=V4_DECREE_ARTICLES, max_seq_length=2304, decree_max_seq=3072)
    assert len(off_calls) == 1 and len(Encoder.calls) == 2
    assert Encoder.calls[0] == off_calls[0] and off_calls[0][1] == 2304  # same document list, same max_seq
    assert len(Encoder.calls[1][0]) == 397 and Encoder.calls[1][1] == 3072
    assert np.array_equal(off.D, on.D) and on.D_dec.shape[0] == 397 and on.max_seq_length == 2304
    assert (on.n_law, len(on.ids)) == (415, 812) and list(on.ids[:415]) == list(off.ids)
    assert set(on.kinds[:415]) == {'법률'} and set(on.kinds[415:]) == {'시행령', '시행규칙'}
    q = '체불 융자 이자 몇프로 이하에요?'
    assert on.search(q, 10) == off.search(q, 10)
    d = on.search_decrees(q, 10)
    assert len(d) == 10 and all(
        h['kind'] in ('시행령', '시행규칙') and ' 시행' in h['law'] and h['law'].startswith(h['parent_law']) for h in d
    )
    assert d[0]['doc'].startswith(f'{d[0]["law"]} {d[0]["article_id"]}({d[0]["title"]})\n')
    assert (on.rank_all([q]) < 415).all()
    with pytest.raises(ValueError, match='하위법령 검색 인덱스'):
        off.search_decrees(q)
    law_only = retriever_mod.Retriever(enc, law_csv=V4_DECREE_ARTICLES, max_seq_length=2304)
    # with decrees off, the 812 CSV yields laws only
    assert len(law_only.ids) == 415 and np.array_equal(law_only.D, off.D)


def test_prompt_format_matches_experiment(enc, eval_data):
    """The prompt for web app hits (3 laws + 2 decrees) matches the experiment (eval_decree) prompt built from the article table character for character."""
    R = retriever_mod.Retriever(enc, law_csv=V4_DECREE_ARTICLES, max_seq_length=2304, decree_max_seq=3072)
    keys = [f'{l} {a}' for l, a in zip(R.laws, R.ids)]
    table = article_table()
    row = pd.read_csv(eval_data / 'v4' / 'decree_ctx_dq_val200.csv', dtype=str, **E).iloc[0]
    ctx = row.ctx_o09.split('|')
    hits = []
    for k in ctx:
        i = keys.index(k)
        h = R._hit(i, 0.5) | {'rerank_score': 0.9, 'emb_rank': 1}
        hits.append(h | {'kind': R.kinds[i], 'parent_law': R.parent_laws[i]} if i >= R.n_law else h)
    assert build_prompt(hits, row.question) == build_prompt([table[k] for k in ctx], row.question)
    assert f'\n\n[4] {ctx[3]}(' in build_prompt(hits, row.question)
    assert build_prompt(hits[:3], 'q') == build_prompt([table[k] for k in ctx[:3]], 'q')


# ---- 4. Service: off and Fast unchanged, only Pro attaches ----
LAWS = [
    ('근로기준법', '제2조', '정의'),
    ('근로기준법', '제26조', '해고의 예고'),
    ('임금채권보장법', '제7조', '퇴직한 근로자에 대한 대지급금의 지급'),
    ('최저임금법', '제6조', '최저임금의 효력'),
]
DECS = [
    ('근로기준법 시행령', '제2조', '평균임금의 계산에서 제외되는 기간과 임금', '시행령', '근로기준법'),
    ('임금채권보장법 시행령', '제24조', '융자 이자', '시행령', '임금채권보장법'),
    ('근로기준법 시행규칙', '제2조', '서식', '시행규칙', '근로기준법'),
    ('최저임금법 시행령', '제5조', '환산', '시행령', '최저임금법'),
]


class DecRet:
    """Same attributes as the 812-article retriever (laws first, decrees after); deterministic search ordered by question length."""

    def __init__(self, *a, decree=True, **kw):
        rows = LAWS + ([d[:3] for d in DECS] if decree else [])
        self.n_law = len(LAWS)
        self.laws = np.array([r[0] for r in rows], dtype=object)
        self.ids = np.array([r[1] for r in rows], dtype=object)
        self.titles = np.array([r[2] for r in rows], dtype=object)
        self.docs = [f'{l} {a}({t})\n본문 {a}' for l, a, t in rows]
        self.kinds = np.array(['법률'] * len(LAWS) + ([d[3] for d in DECS] if decree else []), dtype=object)
        self.parent_laws = np.array([r[0] for r in LAWS] + ([d[4] for d in DECS] if decree else []), dtype=object)
        self.decree_calls = 0

    def rank_all(self, queries):
        return np.array([np.roll(np.arange(self.n_law), -(len(q) % self.n_law)) for q in queries])

    def _hit(self, i, s):
        return {
            'article_id': self.ids[i],
            'title': self.titles[i],
            'doc': self.docs[i],
            'score': s,
            'law': self.laws[i],
        }

    def search(self, q, k=3):
        return [self._hit(int(i), 0.9 - 0.1 * r) for r, i in enumerate(self.rank_all([q])[0][:k])]

    def search_decrees(self, q, k=10):
        self.decree_calls += 1
        order = np.roll(np.arange(len(DECS)), -(len(q) % len(DECS)))[:k] + self.n_law
        return [
            self._hit(int(i), 0.8 - 0.1 * r) | {'kind': self.kinds[i], 'parent_law': self.parent_laws[i]}
            for r, i in enumerate(order)
        ]


class RR:
    """Same output as Reranker.rerank. Scores come from SCORES (article key), else 0.5; setting ERROR fails decree reranking."""

    candidates = 4
    SCORES = {}
    ERROR = None

    def rerank(self, q, cands, top_k=3):
        if self.ERROR and 'kind' in cands[0]:
            raise self.ERROR
        s = [self.SCORES.get(f'{c["law"]} {c["article_id"]}', 0.5) for c in cands]
        return [cands[i] | {'rerank_score': s[i], 'emb_rank': i + 1} for i in decree.rank_order(s)[:top_k]]


class Bot:
    """Record the received hits and answer by citing the last hit (a decree when one is attached)."""

    def __init__(self):
        self.calls = []

    def stream(self, question, hits, system=None, **kw):
        self.calls.append(hits)
        h = hits[-1]
        text = f'【결론】\n답입니다.\n\n【근거 조문】\n{h["law"]} {h["article_id"]}({h["title"]})'
        for c in (text[:5], text[5:]):
            yield types.SimpleNamespace(
                text=c,
                generation_tps=10.0,
                finish_reason='stop',
                prompt_tokens=100,
                prompt_tps=1.0,
                generation_tokens=2,
                peak_memory=1.0,
            )


DC = deploy.DecreeConfig(0.9, 2)


def make(dc=DC, ret=None):
    p = deploy.get_profile()
    return service.LawbotApp(p, ret or DecRet(decree=dc is not None), Bot, RR(), dc)


def ask(a, q, **kw):
    return list(service.ask(a, q, **kw))[-1]


@pytest.fixture
def rr(env):
    env.setattr(RR, 'SCORES', {})
    env.setattr(RR, 'ERROR', None)
    return env


def test_attachment_does_not_change_law_hits(rr, tmp_path):
    log = tmp_path / 'req.jsonl'
    rr.setenv('LAWBOT_REQUEST_LOG', str(log))
    off, on = make(None), make()
    for q in ('해고 예고?', '체불 융자 이자 몇프로?', '평균임금'):
        _, h_off, _, st_off = ask(off, q)
        _, h_on, _, st_on = ask(on, q)
        assert 'decree_rerank' not in st_off and 'n_decree' not in st_off
        assert h_on[:3] == h_off and len(h_off) == 3
        assert all(decree.is_decree(h) for h in h_on[3:]) and len(h_on) == 3 + st_on['n_decree']
        assert all(not decree.is_decree(h) and 'kind' not in h for h in h_on[:3])
    assert on.retriever.decree_calls == 3 and off.retriever.decree_calls == 0
    recs = [json.loads(x) for x in log.read_text().splitlines()]
    assert [r['decree'] for r in recs] == [False, True] * 3
    for r in recs:
        assert r['model'] == 'pro' and '질문' not in json.dumps(r, ensure_ascii=False)
        if r['decree']:
            assert r['decree_rerank_ms'] is not None and r['n_decree'] >= 0
        else:
            assert r['decree_rerank_ms'] is None and r['n_decree'] is None


def test_attached_order_and_prompt(rr):
    rr.setattr(
        RR,
        'SCORES',
        {
            '임금채권보장법 시행령 제24조': 0.97,
            '근로기준법 시행령 제2조': 0.1,
            '최저임금법 시행령 제5조': 0.95,
            '근로기준법 시행규칙 제2조': 0.2,
        },
    )
    on = make()
    q = '해고 예고?'  # top law: Labor Standards Act (score tie -> embedding order)
    _, hits, _, st = ask(on, q)
    top1 = hits[0]['law']
    dec = hits[3:]
    want = decree.attach(st['decree_candidates'], top1, 0.9, 2)
    assert dec == want and len(dec) == 2
    assert [h['parent_law'] == top1 or h['rerank_score'] >= 0.9 for h in dec] == [True, True]
    assert on.llm.calls[-1] == hits  # context articles passed to the LLM = hits on screen
    prompt = build_prompt(hits, q)
    assert prompt.index('[3] ') < prompt.index('[4] ' + dec[0]['law']) < prompt.index('[5] ' + dec[1]['law'])


def test_no_decree_passes_prompt_unchanged(rr):
    """Only decrees of other laws, scoring below tau -> nothing attached; hits, LLM input and prompt match the decree-off path character for character."""
    rr.setattr(RR, 'SCORES', {f'{d[0]} {d[1]}': 0.3 for d in DECS})
    on, off = make(), make(None)
    # no decree belongs to the same law as the top law article
    on.retriever.parent_laws[on.retriever.n_law :] = '다른 법'
    q = '최저임금'
    _, h_on, _, st = ask(on, q)
    _, h_off, _, _ = ask(off, q)
    assert st['n_decree'] == 0 and len(st['decree_candidates']) == 4 and h_on == h_off
    assert build_prompt(h_on, q) == build_prompt(h_off, q)
    assert on.llm.calls[-1] == off.llm.calls[-1]


def test_decree_rerank_error_not_hidden(rr, tmp_path):
    log = tmp_path / 'req.jsonl'
    rr.setenv('LAWBOT_REQUEST_LOG', str(log))
    cause = RuntimeError('리랭커 고장')
    rr.setattr(RR, 'ERROR', cause)
    with pytest.raises(service.AskError, match='rerank: RuntimeError') as e:
        ask(make(), '해고')
    assert (e.value.kind, e.value.stage) == ('rerank', 'rerank') and e.value.__cause__ is cause
    row = json.loads(log.read_text())
    assert row['error_type'] == 'rerank'
    assert row['failure'] == {
        'stage': 'rerank',
        'request_id': row['request_id'],
        'exception': 'RuntimeError',
        'status_code': None,
    }


# ---- 5. Settings ----
def test_decree_config(env):
    assert deploy.decree(deploy.get_profile()) is None and deploy.get_profile().articles == V4_ARTICLES
    env.setenv('LAWBOT_DECREE_ENABLED', '1')
    with pytest.raises(ValueError, match='리랭커가 필요'):
        deploy.decree(deploy.get_profile())
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    p = deploy.get_profile()
    assert p.articles == V4_DECREE_ARTICLES and p.max_seq == 2304
    assert deploy.decree(p) == deploy.DecreeConfig(0.9, 2, 10, 3072)
    for var, bad in (
        ('LAWBOT_DECREE_TAU', '1.5'),
        ('LAWBOT_DECREE_TAU', 'x'),
        ('LAWBOT_DECREE_K', '0'),
        ('LAWBOT_DECREE_ENABLED', 'yes'),
    ):
        env.setenv(var, bad)
        with pytest.raises(ValueError, match=var):
            deploy.decree(deploy.get_profile())
        env.delenv(var)
        env.setenv('LAWBOT_DECREE_ENABLED', '1')
    env.setenv('LAWBOT_DECREE_TAU', '0.8')
    env.setenv('LAWBOT_DECREE_K', '3')
    assert deploy.decree(deploy.get_profile()) == deploy.DecreeConfig(0.8, 3)


def test_max_seq_settings_for_longer_articles(env):
    """v5 tax articles are longer than v4 (longest law 4,246 tokens, decree 5,079). Max tokens come from .env (default: the v4 values)."""
    env.setenv('LAWBOT_DECREE_ENABLED', '1')
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    env.setenv('LAWBOT_MAX_SEQ', '4352')
    env.setenv('LAWBOT_DECREE_MAX_SEQ', '5120')
    p = deploy.get_profile()
    assert p.max_seq == 4352 and deploy.decree(p).max_seq == 5120
    for var in ('LAWBOT_MAX_SEQ', 'LAWBOT_DECREE_MAX_SEQ'):
        for bad in ('0', 'x', '4352.0'):
            env.setenv(var, bad)
            with pytest.raises(ValueError, match=var):
                deploy.decree(deploy.get_profile())
        env.delenv(var)
    p = deploy.get_profile()
    assert p.max_seq == 2304 and deploy.decree(p).max_seq == 3072


def test_load_app_with_decree(env, tmp_path):
    env.setenv('LAWBOT_DECREE_ENABLED', '1')
    made = []
    env.setattr(service, 'Retriever', lambda *a, **kw: made.append(kw) or DecRet())
    env.setattr(service, 'LLM', lambda *a, **kw: Bot())
    env.setattr(service, 'Reranker', lambda *a, **kw: RR())
    with pytest.raises(ValueError, match='리랭커가 필요'):  # rejected before connecting to the model server
        service.load_app()
    assert made == []
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    a = service.load_app()
    assert made == [{'max_seq_length': 2304, 'decree_max_seq': 3072}]
    assert a.decree == DC
    assert manifest.summary(manifest.load(a.profile.articles))['dataset_version'] == 'v4-decree'
    env.setenv('LAWBOT_DECREE_ENABLED', '0')
    made.clear()
    assert service.load_app().decree is None and made == [{'max_seq_length': 2304}]


# ---- 7. Citation checks and display ----
def test_citation_with_decrees():
    R = DecRet()
    keys = citation.article_keys(R)
    assert ('근로기준법 시행령', '제2조') in keys and ('근로기준법', '제2조') in keys and len(keys) == 8
    law_only = citation.article_keys(DecRet(decree=False))
    hits = make().retriever.search('해고 예고?', 3) + [R._hit(4, 0.5) | {'kind': '시행령', 'parent_law': '근로기준법'}]
    cites = citation.citations(
        '【근거 조문】\n근로기준법 시행령 제2조, 근로기준법 시행령 제999조, 최저임금법 시행령 제5조'
    )
    assert [v for _, _, v, _ in citation.check(cites, hits, keys)] == ['ok', 'nonexistent', 'outside']
    assert [v for _, _, v, _ in citation.check(cites, hits, law_only)] == ['ok', 'nonexistent', 'nonexistent']
    assert citation.check(cites, hits, keys)[0][3] is hits[3]


def test_concise_and_cards_with_decree():
    R = DecRet()
    law = [R._hit(i, 0.9) | {'rerank_score': 0.8, 'emb_rank': i + 1} for i in range(3)]
    dec = [
        R._hit(4, 0.7) | {'kind': '시행령', 'parent_law': '근로기준법', 'rerank_score': 0.95, 'emb_rank': 2},
        R._hit(6, 0.6) | {'kind': '시행규칙', 'parent_law': '근로기준법', 'rerank_score': 0.4, 'emb_rank': 1},
    ]
    hits = law + dec
    raw = '【결론】\n제외됩니다.\n\n【근거 조문】\n근로기준법 시행령 제2조, 근로기준법 제2조\n\n【설명】\n…'
    out = answer_format.concise(raw, hits)
    assert (
        '근거: 근로기준법 시행령 제2조(평균임금의 계산에서 제외되는 기간과 임금), 근로기준법 제2조(정의)' in out
    )  # order of citation
    assert '⚠' not in out
    bad = raw.replace('근로기준법 제2조\n', '근로기준법 시행령 제9조\n')
    assert '근로기준법 시행령 제9조⚠확인되지 않은 인용' in answer_format.concise(bad, hits)
    used, unknown, no = answer_format.answer_citations(raw, hits)
    assert used == [dec[0], law[0]] and unknown == [] and not no
    shown, folded = web.sources_data(hits, used, no)['groups']
    assert (shown['label'], shown['open'], folded['label'], folded['open']) == (
        view.CITED_LABEL,
        True,
        '검색만 된 조문',
        False,
    )
    titles = [i['title'] for i in shown['items']]
    assert titles[0] == '근로기준법 제2조 정의' and titles[1].startswith(
        '〔시행령〕 근로기준법 시행령 제2조'
    )  # cited groups list laws first too
    rest = [i['title'] for i in folded['items']]
    assert (
        rest[-1].startswith('〔시행규칙〕 근로기준법 시행규칙 제2조')
        and rest.index('근로기준법 제26조 해고의 예고') < len(rest) - 1
    )
    scores = [i['scores'] for i in shown['items']]
    assert '(임베딩 1위)' in scores[0] and '(하위법령 임베딩 2위)' in scores[1]
    [everything] = web.sources_data(hits)['groups']  # while generating: everything expanded, laws -> decrees
    assert everything['open'] and [i['decree'] for i in everything['items']] == [False, False, False, True, True]
    assert [i['title'][:5] for i in everything['items'][3:]] == ['〔시행령〕', '〔시행규칙']


def test_screen_texts(env):
    on, off = make(), make(None)
    assert '시행령·시행규칙' in view.searching_stats(on) and '시행령' not in view.searching_stats(off)
    assert view.sources_title(on) == '검색된 조문 (법률 3개 + 시행령·시행규칙 최대 2개)'
    assert view.sources_title(off) == '검색된 조문 (상위 3개)'
    assert 'Lawbot Pro는 관련 시행령·시행규칙을 최대 2개' in view.intro_text(on)
    assert view.intro_text(off) == '질문과 관련된 조문 3개를 찾아 그 조문을 근거로 답합니다. '
    st = {'search': 0.1, 'rerank': 1.9, 'decree_search': 0.05, 'decree_rerank': 2.0, 'n_decree': 2, 'load': None}
    assert '시행령·시행규칙 2.05초 (2개 첨부)' in view.fmt_stats('Pro', 'generate', st)
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    env.setenv('LAWBOT_DECREE_ENABLED', '1')
    a = dataclasses.replace(on, profile=deploy.get_profile())
    assert view.data_notice(a) == '법령 기준일 2026-10-20 (데이터 v4-decree · 법률 415 · 시행령 273 · 시행규칙 124)'


def test_check_deploy_decree(env):
    from lawbot import check_deploy

    out = []
    check_deploy.check_decree(deploy.get_profile(), out)
    assert out[0][0] == 'INFO' and '꺼짐' in out[0][1]
    env.setenv('LAWBOT_DECREE_ENABLED', '1')
    out = []
    check_deploy.check_decree(deploy.get_profile(), out)
    assert out[0][0] == 'FAIL' and '리랭커' in out[0][1]
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    p, out = deploy.get_profile(), []
    check_deploy.check_decree(p, out)
    check_deploy.check_articles(p, out)
    check_deploy.check_manifest(p, out)
    assert {lv for lv, _ in out} <= {'OK', 'INFO'}, out
    msgs = ' '.join(m for _, m in out)
    assert '법률 조문이 articles_v4.csv와 같음' in msgs and '비삭제 법률 조문 415개' in msgs and 'v4-decree' in msgs


def test_check_deploy_decree_follows_configured_files(env, tmp_path):
    """With CSVs from another folder such as data/live: law rows are compared with LAWBOT_V4_ARTICLES and decree counts come from the manifest.

    A changed article count from automatic article updates is therefore not a FAIL.
    """
    import json
    import shutil

    from lawbot import check_deploy

    live = tmp_path / 'live'
    live.mkdir()
    for f in ('articles_v4.csv', 'manifest.json', 'law_articles_v4_decree.csv', 'manifest_decree.json'):
        shutil.copy(V4_ARTICLES.parent / f, live / f)
    d = pd.read_csv(live / 'law_articles_v4_decree.csv', **E)
    # one decree removed (mimics new data with a different article count)
    d = d[d['article_id'] != '근로기준법 시행규칙 제2조']
    d.to_csv(live / 'law_articles_v4_decree.csv', index=False, encoding='utf-8-sig')
    m = json.loads((live / 'manifest_decree.json').read_text(encoding='utf-8'))
    m['articles_by_kind']['시행규칙'] -= 1
    (live / 'manifest_decree.json').write_text(json.dumps(m, ensure_ascii=False), encoding='utf-8')
    env.setenv('LAWBOT_DECREE_ENABLED', '1')
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    env.setenv('LAWBOT_V4_DECREE_ARTICLES', str(live / 'law_articles_v4_decree.csv'))
    env.setenv('LAWBOT_V4_ARTICLES', str(live / 'articles_v4.csv'))
    out = []
    check_deploy.check_decree(deploy.get_profile(), out)
    assert ('OK', "하위법령 조문 {'시행령': 273, '시행규칙': 123} (기대 {'시행령': 273, '시행규칙': 123})") in out
    law = pd.read_csv(live / 'articles_v4.csv', **E)
    law.loc[0, 'text'] += ' (개정)'
    law.to_csv(live / 'articles_v4.csv', index=False, encoding='utf-8-sig')
    out = []
    check_deploy.check_decree(deploy.get_profile(), out)
    assert any(
        lv == 'FAIL' and 'articles_v4.csv와 다름' in msg for lv, msg in out
    )  # compared with the configured file, not data/v4


# ---- 8. Evaluation ----
def test_eval_answers_and_refusal_with_decree(rr, tmp_path):
    rr.setattr(ev, 'OUT', tmp_path)
    rr.setattr(RR, 'SCORES', {'임금채권보장법 시행령 제24조': 0.97})
    on, off = make(), make(None)
    t = pd.DataFrame(
        [
            {
                'id': f'T{i}',
                'question': '질문' * (i + 1),
                'article_id': f'{l} {a}',
                'eval_cat': 'A_lsa' if i % 2 else 'B_newlaw',
                'confusable_with': None,
            }
            for i, (l, a, _) in enumerate(LAWS)
        ]
    )
    rr.setattr(ev, 'keywords', lambda *a: pd.DataFrame(columns=['must_include']))
    ev.run_answers(on, t, tmp_path / 'answers_dec.csv')
    a = pd.read_csv(tmp_path / 'answers_dec.csv', keep_default_na=False, **E)
    assert a['top3'].str.count(r'\|').eq(2).all() and a['decrees'].str.len().gt(0).all()
    assert {'decree_search', 'decree_rerank', 'n_decree', 'prompt_tokens'} <= set(a.columns)
    assert ev.hit_table(on) == ev.hit_table(off) and len(ev.hit_table(on)) == 4  # refusal and retrieval use laws only
    sub = t.iloc[2:]  # questions with 3 or more articles from other laws (4 fake laws)
    assert ev.refusal_cases(on, sub, n=2) == ev.refusal_cases(off, sub, n=2)
    ev.run_answers(off, t.head(2), tmp_path / 'answers_x.csv')  # off: same columns as before
    assert 'decrees' not in pd.read_csv(tmp_path / 'answers_x.csv', **E)
    with pytest.raises(SystemExit, match='없는 열'):  # do not append to an existing file with different columns
        ev.run_answers(on, t, tmp_path / 'answers_x.csv')
    ev.run_answers(off, t, tmp_path / 'answers_x.csv')  # the same configuration resumes
    assert len(pd.read_csv(tmp_path / 'answers_x.csv', **E)) == 4
    ev.run_retrieval(on, t, tmp_path / 'retrieval_dec.csv', decree=True)
    r = pd.read_csv(tmp_path / 'retrieval_dec.csv', **E)
    assert {'dec_attached', 'dec_n', 'dec_other', 'dec_rerank_sec'} <= set(r.columns)
    ev.run_retrieval(off, t, tmp_path / 'retrieval_x.csv')
    x = pd.read_csv(tmp_path / 'retrieval_x.csv', **E)
    assert r[x.columns].drop(columns='rerank_sec').equals(x.drop(columns='rerank_sec'))
    ev.summarize('dec', t)
    s = pd.read_csv(tmp_path / 'summary_dec.csv', **E)
    assert '첨부 하위법령 중 다른 법 비율' in set(s['metric'])


def test_eval_decree_stage(rr, tmp_path):
    rr.setattr(ev, 'OUT', tmp_path)
    rr.setattr(RR, 'SCORES', {'임금채권보장법 시행령 제24조': 0.97})
    dq = pd.DataFrame(
        [
            {
                'id': f'D{i}',
                'question': '질' * (i + 1),
                'article_id': f'{d[0]} {d[1]}',
                'question_type': 'situation' if i % 2 else 'keyword',
                'eval_cat': 'C_decree',
            }
            for i, d in enumerate(DECS)
        ]
    )
    sample = tmp_path / 'dq200.csv'
    dq[['id']].head(3).to_csv(sample, index=False, **E)
    rr.setattr(ev, 'DQ_SAMPLE', sample)
    on = make()
    for _ in range(2):  # the second run resumes (skipped)
        ev.run_decree_retrieval(on, dq, tmp_path / 'dqretrieval_t.csv')
        ev.run_decree_answers(on, dq, tmp_path / 'dqanswers_t.csv')
    r = pd.read_csv(tmp_path / 'dqretrieval_t.csv', **E)
    a = pd.read_csv(tmp_path / 'dqanswers_t.csv', keep_default_na=False, **E)
    assert len(r) == 4 and r['in_cands'].all() and (r['n_att'] <= 2).all() and len(a) == 3
    assert {'cite_gold', 'refusal', 'cited_outside_ctx', 'decrees', 'decree_rerank'} <= set(a.columns)
    assert (a['cited_outside_ctx'].astype(int) == 0).all()  # fake answers cite the last context article
    for _, x in a.iterrows():
        assert x['cite_gold'] in (0, 1, '0', '1') and bool(int(x['cite_gold'])) == (x['cited'] == x['gold'])
    ev.summarize('t', pd.DataFrame(columns=['id', 'eval_cat']))
    s = pd.read_csv(tmp_path / 'summary_t.csv', **E)
    assert {'하위법령 검색', '하위법령 답변'} <= set(s['section'])
    assert '정답 하위법령 첨부율' in set(s['metric']) and '정답 하위법령 인용률' in set(s['metric'])
    f = ev.classify('t')
    assert set(f['stage']) == {'dqanswers'}
    ev.rescore('t')
    assert pd.read_csv(tmp_path / 'dqanswers_t.csv', **E)['cite_gold'].tolist() == a['cite_gold'].astype(int).tolist()


def test_score_dq():
    s = ev.score_dq(
        '근로기준법 시행령 제2조',
        '【결론】\n돼요.\n\n【근거 조문】\n근로기준법 시행령 제2조, 제3조',
        ['근로기준법 제2조', '근로기준법 시행령 제2조'],
    )
    assert (s['cite_gold'], s['refusal'], s['cites_decree'], s['cited_outside_ctx']) == (1, False, 1, 1)
    s = ev.score_dq(
        '근로기준법 시행령 제2조', '【결론】\n확인할 수 없습니다.\n\n【근거 조문】\n해당 없음', ['근로기준법 제2조']
    )
    assert (s['cite_gold'], s['refusal'], s['cited_outside_ctx']) == (0, True, 0)


def test_log_summary_old_and_new_lines():
    """Summarize older logs without decree fields together with new ones."""
    from lawbot_tools import log_summary

    base = {
        'status': 'ok',
        'mode': 'local',
        'model': 'pro',
        'search_ms': 50,
        'rerank_ms': 1900,
        'load_ms': None,
        'ttft_ms': 2000,
        'first_text_ms': 2100,
        'total_ms': 15000,
        'peak_gb': 20.0,
        'finish': 'stop',
    }
    old = log_summary.summarize(pd.DataFrame([base]))
    assert any('rerank' in x for x in old) and not any('decree' in x for x in old)
    new = log_summary.summarize(
        pd.DataFrame([base, base | {'decree_search_ms': 40, 'decree_rerank_ms': 2100, 'decree': True, 'n_decree': 2}])
    )
    assert any(x.strip().startswith('decree_rerank') for x in new) and any('첨부 평균 2.00개' in x for x in new)
