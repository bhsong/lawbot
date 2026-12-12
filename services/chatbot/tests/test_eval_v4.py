"""v4 re-evaluation script (eval_v4): citation checks, question sets, staged runs and summaries.

Every stage runs to the end with a fake retriever, reranker and sLLM instead of real models (data/ is read only).
"""

import dataclasses
import json
import subprocess
import types
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

import lawbot_tools.eval_v4 as ev
from lawbot import deploy, service
from lawbot.paths import DATA
from lawbot.reranker import Reranker

E = dict(encoding='utf-8-sig')


# ---- Citation verdicts ----
@pytest.mark.parametrize(
    'answer,expected',
    [
        (
            '【결론】답\n【근거 조문】\n근로기준법 제26조(해고의 예고), 제27조\n【설명】 제99조',
            [('근로기준법', '제26조'), ('근로기준법', '제27조')],
        ),  # numbers written without a law name inherit the preceding law; explanations are excluded
        (
            '【근거 조문】 남녀고용평등법 제19조(육아휴직) 제1항',
            [('남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률', '제19조')],
        ),
        (
            '【근거 조문】 근로자퇴직급여 보장법 제8조의2, 최저임금법 제6조',
            [('근로자퇴직급여 보장법', '제8조의2'), ('최저임금법', '제6조')],
        ),
        ('【근거 조문】 제26조', [(None, '제26조')]),  # without a law name the law is unknown
        # the list of provided articles in a refusal is not a citation
        ('【근거 조문】\n해당 없음 (제공된 조문: 근로기준법 제34조)', []),
        (
            '근로기준법 제36조에 따라 14일 이내에 지급해야 합니다.',
            [('근로기준법', '제36조')],
        ),  # the whole answer when there is no section
    ],
)
def test_citations(answer, expected):
    assert ev.citations(answer) == expected


def test_cite_gold_needs_law_and_no_refusal():
    assert ev.cite_gold('【결론】답\n【근거 조문】 퇴직급여법 제8조', '근로자퇴직급여 보장법 제8조')
    assert not ev.cite_gold(
        '【결론】답\n【근거 조문】 최저임금법 제8조', '근로자퇴직급여 보장법 제8조'
    )  # another law with only the same number
    assert not ev.cite_gold('【근거 조문】 근로기준법 제8조의2', '근로기준법 제8조')
    assert not ev.cite_gold('【결론】확인할 수 없습니다.\n【근거 조문】 근로기준법 제8조', '근로기준법 제8조')


# ---- Questions ----
@pytest.mark.dataset
def test_test_split_and_sample():
    t = ev.load_test()
    assert len(t) == 2075 and t['eval_cat'].value_counts().to_dict() == {'B_newlaw': 1425, 'A_lsa': 650}
    kw = ev.keywords()
    a = t[t.eval_cat == 'A_lsa']
    assert set(a['id']) <= set(kw.index)  # same questions as the existing 650 keyword questions
    s = ev.answer_sample(t, 200)
    assert s['eval_cat'].value_counts().to_dict() == {'A_lsa': 100, 'B_newlaw': 100}
    assert s['id'].tolist() == ev.answer_sample(t, 200)['id'].tolist()  # fixed seed
    articles = pd.read_csv(deploy.get_profile().articles, **E)
    assert set(t['article_id']) <= set(articles['article_id'])


@pytest.mark.dataset
def test_keyword_fix_follows_2026_amendment():
    # the 2026-04-07 amendment moved the unpaid-wage penalty to Article 107 (5 years, 50 million KRW): align the v4 gold article and keywords
    t = ev.load_test().set_index('id')
    arts = pd.read_csv(deploy.get_profile().articles, **E).set_index('article_id')
    assert '5년 이하' in arts.loc['근로기준법 제107조', 'text'] and '제43조' in arts.loc['근로기준법 제107조', 'text']
    kw = ev.keywords()
    for i in ev.KEYWORD_FIX:
        assert t.loc[i, 'article_id'] == '근로기준법 제107조'
        assert '5년이하' in kw.loc[i, 'must_include']
    raw = pd.read_csv(DATA / 'labor_eval_keywords.csv', **E).set_index('id')
    assert '3년이하' in raw.loc['Q2443', 'must_include']  # the evaluation file itself is unchanged


@pytest.mark.dataset
def test_oos_reclassification():
    oos = pd.read_csv(DATA / 'oos_eval.csv', **E)
    inside = oos[oos['source'].isin(ev.OOS_IN_SCOPE)]
    assert len(inside) == 27 and len(oos) - len(inside) == 75
    assert set(ev.OOS_IN_SCOPE.values()) <= set(ev.LAW_ALIASES)
    # citation checks know every law in the article data (the 7 v4 laws plus the 11 v5 tax and insurance laws)
    laws = set(pd.read_csv(deploy.get_profile().articles, **E)['law'])
    laws |= set(pd.read_csv(DATA / 'v5' / 'articles_v5.csv', **E)['law'])
    assert set(ev.LAW_ALIASES) == laws


# ---- Stage runs (fake model) ----
ARTS = [
    ('근로기준법', '제26조', '해고의 예고'),
    ('근로기준법', '제36조', '금품 청산'),
    ('최저임금법', '제6조', '최저임금의 효력'),
    ('근로자퇴직급여 보장법', '제8조', '퇴직금제도의 설정 등'),
    ('임금채권보장법', '제7조', '퇴직한 근로자에 대한 대지급금의 지급'),
    ('파견근로자 보호 등에 관한 법률', '제5조', '근로자파견 대상 업무 등'),
]


class Ret:
    def __init__(self):
        self.laws = np.array([a[0] for a in ARTS])
        self.ids = np.array([a[1] for a in ARTS])
        self.titles = np.array([a[2] for a in ARTS])
        self.docs = [f'{l} {a}({t})\n본문' for l, a, t in ARTS]

    def rank_all(self, queries):
        return np.array([np.roll(np.arange(len(ARTS)), -(len(q) % len(ARTS))) for q in queries])

    def search(self, q, k=3):
        order = self.rank_all([q])[0][:k]
        return [
            {'article_id': self.ids[i], 'title': self.titles[i], 'doc': self.docs[i], 'score': 0.5, 'law': self.laws[i]}
            for i in order
        ]


class RR:
    candidates = 6

    def rerank(self, q, cands, top_k=3):
        return [c | {'rerank_score': 0.5, 'emb_rank': i} for i, c in enumerate(reversed(cands), 1)][:top_k]


class Bot:
    systems = []

    def stream(self, question, hits, system=None):
        Bot.systems.append(system)
        h = hits[0]
        text = (
            '【결론】\n확인할 수 없습니다.\n\n【근거 조문】\n해당 없음'
            if '날씨' in question
            else f'【결론】\n답입니다.\n\n【근거 조문】\n{h["law"]} {h["article_id"]}({h["title"]})'
        )
        for c in (text[:5], text[5:]):
            yield types.SimpleNamespace(
                text=c,
                generation_tps=10.0,
                finish_reason='stop',
                prompt_tokens=1,
                prompt_tps=1.0,
                generation_tokens=2,
                peak_memory=1.0,
            )


def fake_app(rerank=True, *, settings=None):
    p = deploy.get_profile()
    return service.LawbotApp(p, Ret(), Bot, RR() if rerank else None)


def frame(n=6):
    rows = [
        {
            'id': f'T{i}',
            'question': '질문' * (i + 1),
            'article_id': f'{l} {a}',
            'eval_cat': 'A_lsa' if i % 2 else 'B_newlaw',
            'confusable_with': None,
        }
        for i, (l, a, _) in enumerate(ARTS[:n])
    ]
    return pd.DataFrame(rows)


def test_stages_end_to_end_and_resume(tmp_path, env):
    env.setattr(ev, 'OUT', tmp_path)
    app, t = fake_app(), frame()
    kw = pd.DataFrame(
        {
            'must_include': '[["답"]]',
            'must_not_include': '[]',
            'must_not_in_conclusion': '[]',
            'article_id': '제26조',
            'confusable_with': '',
        },
        index=t.loc[t.eval_cat == 'A_lsa', 'id'],
    )
    env.setattr(ev, 'keywords', lambda *a: kw)
    for _ in range(2):  # the second run skips finished questions
        ev.run_retrieval(app, t, tmp_path / 'retrieval_x.csv')
        ev.run_answers(app, t, tmp_path / 'answers_x.csv')
        ev.run_oos(app, tmp_path / 'oos_x.csv')
        ev.run_refusal(app, t, tmp_path / 'refusal_x.csv')
    r = pd.read_csv(tmp_path / 'retrieval_x.csv', **E)
    assert len(r) == 6 and r['id'].is_unique
    assert ((r['emb_rank'] >= 1) & (r['emb_rank'] <= 6)).all() and (r['rr_rank'] <= 6).all()
    a = pd.read_csv(tmp_path / 'answers_x.csv', **E)
    assert len(a) == 6 and (a['cite_v4'] == a['top3'].str.split('|').str[0].eq(a['gold'])).all()
    assert (
        a.loc[a.eval_cat == 'A_lsa', 'total_v4'].notna().all()
        and a.loc[a.eval_cat == 'B_newlaw', 'total_v4'].isna().all()
    )
    assert {'search', 'rerank', 'ttft', 'total'} <= set(a.columns)  # measurements from the web app path (ask)
    o = pd.read_csv(tmp_path / 'oos_x.csv', **E)
    assert len(o) == 122 and o['scope'].value_counts().to_dict() == {'out': 75, 'in_reclassified': 27, 'in_control': 20}
    assert not o.loc[o['scope'] == 'out', 'cites_law'].any()  # out-of-scope questions have no '해당 법률'
    f = pd.read_csv(tmp_path / 'refusal_x.csv', **E)
    assert len(f) == 12 and f['test'].value_counts().to_dict() == {'다른 법률 조문': 6, '비슷한 조문': 6}
    for _, x in f.iterrows():
        gold = t.set_index('id').loc[x['id'].split(':')[0], 'article_id']
        ctx = x['context'].split('|')
        assert len(ctx) == 3 and gold not in ctx
        if x['test'] == '다른 법률 조문':
            assert not any(c.startswith(gold.rsplit(' ', 1)[0] + ' ') for c in ctx)
    assert set(Bot.systems) == {None}  # refusal answers use the model's own system
    s = ev.summarize('x', t)
    got = {(r.section, r.group, r.metric): r.value for r in s.itertuples()}
    assert got[('검색', '전체', '임베딩 Recall@10')] == 1.0
    assert got[('답변', 'A_lsa', '종합 점수')] == a.loc[a.eval_cat == 'A_lsa', 'total_v4'].mean().round(4)
    assert ('범위 밖', '범위 밖 전체', '거절률') in got and ('정답 없는 참고 조문', '비슷한 조문', '거절률') in got
    assert (tmp_path / 'summary_x.csv').exists()


def test_retrieval_without_reranker(tmp_path, env):
    ev.run_retrieval(fake_app(rerank=False), frame(), tmp_path / 'r.csv')
    assert 'rr_rank' not in pd.read_csv(tmp_path / 'r.csv', **E)


def test_default_stage_is_all(env, monkeypatch, tmp_path):
    # without a stage, run all four stages in order and then summarize
    calls = []
    monkeypatch.setattr(ev, 'OUT', tmp_path)
    monkeypatch.setattr(service, 'load_app', fake_app)
    for name in ('run_retrieval', 'run_answers', 'run_oos', 'run_refusal'):
        monkeypatch.setattr(ev, name, lambda *a, n=name, **k: calls.append(n))
    monkeypatch.setattr(ev, 'summarize', lambda tag, test: calls.append(('summary', tag)))
    monkeypatch.setattr('sys.argv', ['lawbot-eval-v4'])
    ev.main()
    assert calls == ['run_retrieval', 'run_answers', 'run_oos', 'run_refusal', ('summary', 'rr')]


def test_evaluation_keeps_csv_source_when_web_uses_db(env, tmp_path):
    env.setenv('LAWBOT_CORPUS', 'db')
    env.setenv('LAWBOT_DB', str(tmp_path / 'web.db'))
    env.setattr(ev, 'OUT', tmp_path)
    env.setattr(ev, 'run_retrieval', lambda *args, **kwargs: None)
    env.setattr('sys.argv', ['lawbot-eval-v4', 'retrieval'])

    def load_app(settings=None):
        assert settings is not None and settings.corpus == 'csv'
        return fake_app()

    env.setattr(service, 'load_app', load_app)
    ev.main()


def test_rescore_updates_only_scores(tmp_path, env):
    env.setattr(ev, 'OUT', tmp_path)
    ans = '【결론】\n제공된 조문은 노동법 내용이라 날씨에 대한 근거를 찾을 수 없습니다.\n\n【근거 조문】\n근로기준법 제26조(해고의 예고)'
    pd.DataFrame(
        [
            {
                'id': 'OOS001',
                'scope': 'out',
                'category': 'unrelated',
                'source': '날씨',
                'refusal': False,
                'cited': '근로기준법 제26조',
                'cites_any': True,
                'cites_law': False,
                'cite_gold': 0,
                'retrieved_law': False,
                'top3': 'x',
                'total': 3.5,
                'answer': ans,
            }
        ]
    ).to_csv(tmp_path / 'oos_t.csv', index=False, **E)
    ev.rescore('t')
    o = pd.read_csv(tmp_path / 'oos_t.csv', **E).iloc[0]
    # listing the provided articles while refusing is not a forced application
    assert bool(o['refusal']) and not bool(o['cites_any'])
    assert o['answer'] == ans and o['total'] == 3.5  # answers and measurements unchanged


def test_rescore_keeps_measured_floats(tmp_path, env):
    """With the same scoring rules, rescoring produces a byte-identical file (including the last digit of measurements, regardless of pandas version)."""
    env.setattr(ev, 'OUT', tmp_path)
    ans = '【결론】\n거절합니다. 근거를 찾을 수 없습니다.'
    pd.DataFrame(
        [
            {
                'id': 'X:similar',
                'test': '비슷한 조문',
                'context': 'a|b|c',
                'refusal': True,
                'cited': '',
                'sec': 0.025005457981023937,
                'answer': ans,
            }
        ]
    ).to_csv(tmp_path / 'refusal_t.csv', index=False, **E)
    before = (tmp_path / 'refusal_t.csv').read_bytes()
    ev.rescore('t')
    assert (tmp_path / 'refusal_t.csv').read_bytes() == before
    assert '0.025005457981023937' in (tmp_path / 'refusal_t.csv').read_text(encoding='utf-8-sig')


# ---- Failure types (fail_<tag>.csv) ----
def failed_independent(stage, d):
    """Failed questions are counted separately from failure types, as the metric defines."""
    if stage == 'answers':
        kw = d['total_v4'].notna() & (d['eval_cat'] == 'A_lsa')
        return int(((d['cite_v4'] == 0) | (kw & (d['total_v4'] < 1))).sum())
    if stage == 'oos':
        return int(
            ((d['scope'] == 'out') & ~d['refusal']).sum()
            + ((d['scope'] == 'in_reclassified') & ~d['cites_law']).sum()
            + ((d['scope'] == 'in_control') & (d['cite_gold'] == 0)).sum()
        )
    return int((~d['refusal']).sum())


def test_classify_saved_test_results(tmp_path, env):
    """Rescoring the 10-25 test results: failure-type totals equal failed questions, and the result CSV does not change."""
    import shutil

    src = Path(__file__).with_name('fixtures') / 'recorded_results' / 'v4'
    for f in src.glob('*_pro_concise_rr.csv'):
        shutil.copy(f, tmp_path / f.name)
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    env.setattr(ev, 'OUT', tmp_path)
    f = ev.classify('pro_concise_rr')
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.name in before} == before
    assert set(f['fail_type']) - {''} <= set(ev.FAIL_TYPES)
    for stage in ('answers', 'oos', 'refusal'):
        d = pd.read_csv(tmp_path / f'{stage}_pro_concise_rr.csv', **E)
        got = f[(f['stage'] == stage) & (f['fail_type'] != '')]
        assert len(f[f['stage'] == stage]) == len(d) and len(got) == failed_independent(stage, d)
    counts = f[f['fail_type'] != ''].groupby(['stage', 'fail_type']).size().to_dict()
    assert counts == {
        ('answers', 'retrieval_miss'): 7,
        ('answers', 'rerank_drop'): 10,
        ('answers', 'false_refusal'): 2,
        ('answers', 'missing_keyword'): 16,
        ('answers', 'forbidden_phrase'): 1,
        ('oos', 'answered_without_basis'): 3,
        ('oos', 'false_refusal'): 4,
        ('oos', 'not_retrieved'): 1,
        ('oos', 'cite_missing'): 2,
        ('refusal', 'answered_without_basis'): 31,
    }
    assert (tmp_path / 'fail_pro_concise_rr.csv').exists()


def row(**kw):
    base = {
        'id': 'Q1',
        'eval_cat': 'B_newlaw',
        'gold': '근로기준법 제26조',
        'retrieved': True,
        'refusal': False,
        'cite_v4': 0,
        'total_v4': float('nan'),
        'group_score': float('nan'),
        'missing_groups': '',
        'must_not_hits': '',
        'top3': '근로기준법 제26조|최저임금법 제6조|근로기준법 제43조',
        'cited': '',
        'finish': 'stop',
        'answer': '【결론】\n답입니다.\n\n【근거 조문】\n근로기준법 제43조',
    }
    return pd.Series(base | kw)


@pytest.mark.parametrize(
    'kw,ranks,expected',
    [
        ({'cite_v4': 1}, {}, ''),  # pass
        ({'retrieved': False}, {'Q1': (16, 999)}, 'retrieval_miss'),
        ({'retrieved': False}, {'Q1': (4, 5)}, 'rerank_drop'),
        ({'retrieved': False}, {}, 'not_retrieved'),  # no retrieval result
        ({'refusal': True}, {}, 'false_refusal'),
        ({'answer': '【결론】\n답\n【근거 조문】\n최저임금법 제26조'}, {}, 'cite_wrong_law'),
        ({'answer': '【결론】\n답\n【근거 조문】\n근로기준법 제36조'}, {}, 'cite_outside'),
        ({'answer': '【결론】\n답\n【근거 조문】\n근로기준법 제35조'}, {}, 'cite_nonexistent'),  # deleted article
        ({'eval_cat': 'A_lsa', 'cite_v4': 1, 'total_v4': 0.5, 'group_score': 0.5}, {}, 'missing_keyword'),
        ({'eval_cat': 'A_lsa', 'cite_v4': 1, 'total_v4': 0.5, 'group_score': 1.0}, {}, 'forbidden_phrase'),
        ({'eval_cat': 'A_lsa', 'cite_v4': 1}, {}, ''),  # val A_lsa: no keyword criteria
        ({'answer': '답만 씀'}, {}, 'format'),
        ({'answer': '【결론】\n답이', 'finish': 'length'}, {}, 'truncated'),
        ({}, {}, 'cite_missing'),  # cites only other retrieved articles
    ],
)
def test_fail_answer_rules(kw, ranks, expected):
    assert ev.fail_answers(row(**kw), ranks, ev.article_keys())[0] == expected


# ---- val split ----
@pytest.mark.dataset
def test_val_split_and_sample():
    v = ev.load_test('val')
    assert len(v) == 1110 and v['eval_cat'].value_counts().to_dict() == {'B_newlaw': 719, 'A_lsa': 391}
    assert not set(v['id']) & set(ev.load_test()['id'])
    s = ev.answer_sample(v, 200)
    # same sample as the decree experiment
    assert set(s['id']) == set(pd.read_csv(DATA / 'v4' / 'decree_ctx_val200.csv', **E)['id'])
    a = s[s.eval_cat == 'A_lsa'].iloc[0]
    sc = ev.score_answer(
        a['id'], 'A_lsa', a['article_id'], f'【결론】답\n【근거 조문】{a["article_id"]}', ev.keywords()
    )
    assert sc['cite_v4'] == 1 and sc['total_v4'] is None  # val has no keyword criteria


def test_val_skips_oos_and_records_run(env, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(ev, 'OUT', tmp_path)
    monkeypatch.setattr(service, 'load_app', fake_app)
    for name in ('run_retrieval', 'run_answers', 'run_oos', 'run_refusal'):
        monkeypatch.setattr(ev, name, lambda *a, n=name, **k: calls.append((n,)))
    monkeypatch.setattr(ev, 'summarize', lambda tag, test: calls.append(('summary', tag, len(test))))
    monkeypatch.setattr('sys.argv', ['lawbot-eval-v4', '--split', 'val'])
    ev.main()
    # out-of-scope questions are for evaluation only
    assert [c[0] for c in calls] == ['run_retrieval', 'run_answers', 'run_refusal', 'summary']
    assert calls[-1] == ('summary', 'rr_val', len(ev.load_test('val')))
    meta = json.loads((tmp_path / 'run_rr_val.json').read_text(encoding='utf-8'))
    run = meta['runs'][0]
    assert (run['mode'], run['split'], run['model']) == ('api', 'val', 'pro') and 'fmt' not in run
    assert run['model_id'] == 'qwen3.8-27b-4bit' and run['emb_model'] == 'lawbot-emb-v4'
    assert run['info'] is None  # the fake retriever has no model server client (the real one lists /v1/models)
    assert run['dataset']['dataset_version'] == 'v4' and 'commit' in run
    ev.main()  # resuming adds one more run record
    assert len(json.loads((tmp_path / 'run_rr_val.json').read_text(encoding='utf-8'))['runs']) == 2
    monkeypatch.setattr('sys.argv', ['lawbot-eval-v4', 'oos', '--split', 'val'])
    with pytest.raises(SystemExit, match='평가 전용'):
        ev.main()


# ---- compare ----
def write_summary(path, cite, n=200, refusal_hit=0.01):
    pd.DataFrame(
        [
            {'section': '답변', 'group': '전체', 'metric': '조문 인용 정확도(법령명 포함)', 'value': cite, 'n': n},
            {'section': '답변', 'group': '전체', 'metric': '거짓 거절률(검색 적중)', 'value': refusal_hit, 'n': n},
            {'section': '검색', 'group': '전체', 'metric': '리랭킹 Recall@3', 'value': 0.94, 'n': 1110},
        ]
    ).to_csv(path, index=False, **E)


def test_compare_warns(tmp_path, env, capsys):
    env.setattr(ev, 'OUT', tmp_path)
    write_summary(tmp_path / 'summary_a.csv', 0.90)
    write_summary(tmp_path / 'summary_b.csv', 0.89)  # a 0.01 drop: within the 0.02 threshold
    assert ev.compare('a', 'b') == []
    write_summary(tmp_path / 'summary_c.csv', 0.85, refusal_hit=0.03)
    warn = ev.compare('a', 'c')
    assert any('조문 인용 정확도' in w for w in warn) and any('거짓 거절률(검색 적중)' in w for w in warn)
    write_summary(tmp_path / 'summary_d.csv', 0.90, n=100)
    assert any('문항 수가 다름' in w for w in ev.compare('a', 'd'))
    for t, ft in (('a', 'cite_missing'), ('c', 'false_refusal')):
        pd.DataFrame([{'stage': 'answers', 'id': 'Q9', 'group': 'A_lsa', 'fail_type': ft, 'detail': ''}]).to_csv(
            tmp_path / f'fail_{t}.csv', index=False, **E
        )
    capsys.readouterr()
    ev.compare('a', 'c')
    out = capsys.readouterr().out
    assert '[실패 유형별 건수]' in out and 'c answers false_refusal: Q9' in out
    with pytest.raises(SystemExit, match=r'summary_x.csv이 없습니다'):
        ev.compare('a', 'x')
    env.setattr('sys.argv', ['lawbot-eval-v4', 'compare', '--base', 'a', '--new', 'c', '--strict'])
    with pytest.raises(SystemExit) as e:
        ev.main()
    assert e.value.code == 1


@pytest.mark.parametrize('problem', ['missing', 'nan', 'zero', 'duplicate'])
def test_strict_compare_rejects_incomplete_metrics(tmp_path, env, problem):
    env.setattr(ev, 'OUT', tmp_path)
    base = tmp_path / 'summary_a.csv'
    write_summary(base, 0.90)
    data = pd.read_csv(base, **E)
    match problem:
        case 'missing':
            data = data.iloc[1:]
        case 'nan':
            data.loc[0, 'value'] = float('nan')
        case 'zero':
            data.loc[0, 'n'] = 0
        case 'duplicate':
            data = pd.concat([data, data.iloc[:1]])
    data.to_csv(tmp_path / 'summary_b.csv', index=False, **E)
    env.setattr('sys.argv', ['lawbot-eval-v4', 'compare', '--base', 'a', '--new', 'b', '--strict'])
    with pytest.raises(SystemExit) as exc:
        ev.main()
    assert exc.value.code == 1 or '중복' in str(exc.value)


def test_compare_warns_when_no_main_metric_is_comparable(tmp_path, env):
    env.setattr(ev, 'OUT', tmp_path)
    for tag in ('a', 'b'):
        row = {'section': '검색', 'group': '전체', 'metric': '임베딩 Recall@1', 'value': 0.8, 'n': 10}
        pd.DataFrame([row]).to_csv(tmp_path / f'summary_{tag}.csv', index=False, **E)
    assert ev.compare('a', 'b')


def test_git_state_detects_changes_in_monorepo_source(tmp_path, env):
    def git(*args):
        return subprocess.run(['git', *args], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    git('init', '-q')
    source = tmp_path / 'services' / 'example.py'
    source.parent.mkdir()
    source.write_text('value = 1\n', encoding='utf-8')
    git('add', '.')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'initial')
    env.setattr(ev, 'ROOT', tmp_path)
    head = git('rev-parse', 'HEAD')
    assert ev.git_state() == (head, False)
    source.write_text('value = 2\n', encoding='utf-8')
    assert ev.git_state() == (head, True)


def test_resume_concurrent_keeps_order_and_resumes(tmp_path, monkeypatch):
    """--concurrency: answered concurrently but written in question order, existing ids skipped, throughput recorded."""
    import threading
    import time as _time

    monkeypatch.setattr(ev, 'WORKERS', 3)
    monkeypatch.setattr(ev, 'STAGE_TIMES', {})
    running, peak, lock = [0], [0], threading.Lock()

    def fn(i, delay):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        _time.sleep(delay)  # the earlier question finishes later
        with lock:
            running[0] -= 1
        return {'id': i, 'v': int(i[1:]) * 10}

    path = tmp_path / 'r.csv'
    items = [(f'q{i}', 0.03 * (6 - i)) for i in range(6)]
    ev.resume(path, items[:4], fn, 'answers')
    ev.resume(path, items, fn, 'answers')
    df = pd.read_csv(path, encoding='utf-8-sig')
    assert df['id'].tolist() == [f'q{i}' for i in range(6)] and df['v'].tolist() == [0, 10, 20, 30, 40, 50]
    assert peak[0] == 3
    assert ev.STAGE_TIMES['answers']['n'] == 2  # the 2 remaining in the second run


# ---- v5 (labor + tax and insurance) ----
def test_v5_questions_split_by_gold_kind_and_keep_v4_samples():
    """D_tax runs law retrieval and answers when the gold article is a law (including supplementary special cases), the decree stage for decrees; v4 questions and samples are unchanged."""
    v4, t = ev.load_test('val'), ev.load_test('val', 'v5')
    tax = t[t['eval_cat'] == 'D_tax']
    assert t[t['eval_cat'] != 'D_tax'].reset_index(drop=True).equals(v4)
    assert len(tax) and not tax['article_id'].map(ev.gold_is_decree).any()
    dq, dq_v4 = ev.load_decree_questions('val', 'v5'), ev.load_decree_questions('val')
    dq_tax = dq[dq['eval_cat'] == 'D_tax']
    assert len(dq) == len(dq_v4) + len(dq_tax) and dq_tax['article_id'].map(ev.gold_is_decree).all()
    assert len(tax) + len(dq_tax) == len(ev.load_tax('val'))  # all val questions of split_tax_v5.csv
    s = ev.answer_sample(t, 200, n_tax=100)
    assert s[s['eval_cat'] != 'D_tax']['id'].tolist() == ev.answer_sample(v4, 200)['id'].tolist()
    assert (s['eval_cat'] == 'D_tax').sum() == min(100, len(tax)) and s['id'].tolist() == ev.answer_sample(
        t, 200, n_tax=100
    )['id'].tolist()
    assert ev.answer_sample(v4, 200).equals(ev.answer_sample(v4, 200, n_tax=100))  # v4 has no D_tax


@pytest.mark.dataset
def test_v5_val_tax_question_count():
    assert len(ev.load_tax('val')) == 2052  # all val questions of split_tax_v5.csv


def test_v5_tax_answers_use_answer_key_keywords(eval_data):
    t = ev.load_test('val', 'v5')
    q = t[t['eval_cat'] == 'D_tax'].iloc[0]
    kw = ev.keywords('v5')
    key = pd.read_csv(eval_data / 'v5' / 'answer_key_tax_v5.csv', **E).set_index('answer_key').loc[q['answer_key']]
    assert kw.loc[q['id'], 'must_include'] == key['must_include']
    good = key['answer'].replace('【근거 조문】', f'【근거 조문】\n{q["article_id"]}\n', 1)
    sc = ev.score_answer(q['id'], 'D_tax', q['article_id'], good, kw)
    assert sc['cite_v4'] == 1 and sc['group_score'] == 1.0 and sc['total_v4'] is not None
    assert ev.keywords().equals(ev.keywords('v4'))


def test_v5_oos_moves_oos073_into_scope(monkeypatch):
    monkeypatch.setattr(ev, 'DATASET', 'v5')
    items = {i[0]: i for i in ev.oos_items()}
    assert items['OOS073'][4] == '조세특례제한법' and items['OOS074'][4] == '소득세법'  # user decision
    assert ev.oos_scope('oos', items['OOS073'][4]) == 'in_reclassified'
    assert ev.oos_scope('oos', items['OOS074'][4]) == 'out'
    monkeypatch.setattr(ev, 'DATASET', 'v4')
    assert {i[0]: i for i in ev.oos_items()}['OOS073'][4] == '소득세법'
    assert ev.oos_scope('oos', '조세특례제한법') == 'out'


def test_v5_summary_by_gold_length(tmp_path, monkeypatch):
    """Retrieval and answers by gold-article length bucket (data/v5/doc_tokens_v5.csv), to decide whether to keep per-article embeddings."""
    monkeypatch.setattr(ev, 'OUT', tmp_path)
    monkeypatch.setattr(ev, 'DATASET', 'v5')
    tokens = pd.read_csv(DATA / 'v5' / 'doc_tokens_v5.csv', **E)
    short = tokens.loc[tokens['tokens'].astype(int) <= 1000, 'article'].iloc[0]
    long = tokens.loc[tokens['tokens'].astype(int) > 2304, 'article'].iloc[0]
    t = pd.DataFrame({'id': ['a', 'b'], 'eval_cat': ['D_tax', 'D_tax'], 'article_id': [short, long]})
    pd.DataFrame({'id': ['a', 'b'], 'emb_rank': [1, 20], 'rr_rank': [1, 999]}).assign(rerank_sec=0.1).to_csv(
        tmp_path / 'retrieval_x.csv', index=False, **E
    )
    s = ev.summarize('x', t)
    got = {(r.section, r.group, r.metric): r.value for r in s.itertuples()}
    assert got[('검색 길이', '1,000토큰 이하', '리랭킹 Recall@3')] == 1.0
    assert got[('검색 길이', '2,304토큰 초과', '리랭킹 Recall@3')] == 0.0


def test_v5_main_adds_tax_questions_and_writes_results_v5(env, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(ev, 'OUT', tmp_path / 'v4')
    monkeypatch.setattr(ev, 'DATASET', 'v4')  # globals changed by main: restored to v4 after the test
    monkeypatch.setattr(service, 'load_app', fake_app)
    monkeypatch.setattr(ev, 'run_retrieval', lambda app, test, path, **k: calls.append(('retrieval', len(test), path)))
    monkeypatch.setattr(ev, 'run_answers', lambda app, sample, path: calls.append(('answers', len(sample), path)))
    monkeypatch.setattr(ev, 'run_refusal', lambda app, sample, path: calls.append(('refusal', sample)))
    monkeypatch.setattr(ev, 'summarize', lambda tag, test: calls.append(('summary', tag)))
    monkeypatch.setattr('sys.argv', ['lawbot-eval-v4', '--split', 'val', '--dataset', 'v5', '--n-tax', '50'])
    ev.main()
    v5_val = ev.load_test('val', 'v5')
    assert calls[0] == ('retrieval', len(v5_val), tmp_path / 'v5' / 'retrieval_rr_val.csv')
    # v4 sample of 200 + 50 D_tax
    assert calls[1][:2] == ('answers', len(ev.answer_sample(v5_val, 200, n_tax=50)))
    v4_sample = ev.answer_sample(ev.load_test('val'), 200)
    # the no-gold-context test uses the same questions as v4
    assert calls[2][1]['id'].tolist() == v4_sample['id'].tolist()
    run = json.loads((tmp_path / 'v5' / 'run_rr_val.json').read_text(encoding='utf-8'))['runs'][0]
    assert (run['eval_dataset'], run['n_tax']) == ('v5', 50)


def test_decree_retrieval_stage_runs_without_answers(env, monkeypatch, tmp_path):
    """Decree retrieval only (no generation): one run with a large LAWBOT_DECREE_K to choose the attachment count."""
    calls = []
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    env.setenv('LAWBOT_DECREE_ENABLED', '1')
    monkeypatch.setattr(ev, 'OUT', tmp_path / 'v4')
    monkeypatch.setattr(ev, 'DATASET', 'v4')
    monkeypatch.setattr(service, 'load_app', lambda settings: dataclasses.replace(fake_app(), decree=settings.decree))
    monkeypatch.setattr(ev, 'run_decree_retrieval', lambda app, dq, path: calls.append(('dqr', len(dq), path.name)))
    monkeypatch.setattr(ev, 'run_decree_answers', lambda *a, **k: calls.append(('dqa',)))
    monkeypatch.setattr('sys.argv', ['lawbot-eval-v4', 'decree-retrieval', '--split', 'val', '--dataset', 'v5'])
    ev.main()
    assert calls == [('dqr', len(ev.load_decree_questions('val', 'v5')), 'dqretrieval_rr_dec_val.csv')]


@pytest.fixture
def candidate_app():
    laws = [{'law': '시험법', 'article_id': f'제{i}조', 'doc': f'법률 본문 {i}'} for i in range(1, 13)]
    decrees = [
        {'law': law, 'article_id': f'제{i}조', 'doc': f'하위법령 본문 {i}', 'parent_law': parent}
        for i, (law, parent) in enumerate(
            [('시험법 시행령', '시험법'), ('다른법 시행규칙', '다른법'), ('시험법 시행규칙', '시험법')], 1
        )
    ]
    retriever = types.SimpleNamespace(
        laws=[h['law'] for h in laws],
        ids=[h['article_id'] for h in laws],
        rank_all=Mock(return_value=np.array([list(range(2, 12)) + [0, 1]])),
        search=Mock(side_effect=lambda q, k: laws[:k]),
        search_decrees=Mock(side_effect=lambda q, k: decrees[:k]),
    )
    client = Mock()
    client.rerank.side_effect = lambda model, q, docs, task, **kwargs: [
        (i + 1) / (len(docs) + 1) for i in range(len(docs))
    ]
    return types.SimpleNamespace(
        retriever=retriever,
        reranker=Reranker(client, 'stub', candidates=12),
        decree=types.SimpleNamespace(candidates=3, tau=0.9, k=2),
    )


def test_retrieval_records_top_ten_without_extra_calls(candidate_app, tmp_path):
    app = candidate_app
    path = tmp_path / 'retrieval.csv'
    questions = pd.DataFrame([{'id': 'a', 'question': '질문', 'article_id': '시험법 제1조'}])

    ev.run_retrieval(app, questions, path, decree=True)

    app.retriever.rank_all.assert_called_once()
    assert app.retriever.rank_all.call_args.args[0].tolist() == ['질문']
    app.retriever.search.assert_called_once_with('질문', k=12)
    app.retriever.search_decrees.assert_called_once_with('질문', k=3)
    assert [call.args[2] for call in app.reranker.client.rerank.call_args_list] == [
        [f'법률 본문 {i}' for i in range(1, 13)],
        [f'하위법령 본문 {i}' for i in range(1, 4)],
    ]

    rows = pd.read_csv(path, **E)
    assert list(rows.columns) == [
        'id',
        'emb_rank',
        'rerank_sec',
        'rr_rank',
        'rr_top3',
        'dec_attached',
        'dec_n',
        'dec_other',
        'dec_rerank_sec',
        'emb_top10',
        'rr_top10',
    ]
    row = rows.iloc[0]
    assert (row['emb_rank'], row['rr_rank']) == (11, 12)
    assert row['emb_top10'].split('|') == [f'시험법 제{i}조' for i in range(3, 13)]
    assert row['rr_top10'].split('|') == [f'시험법 제{i}조' for i in range(12, 2, -1)]
    assert row['rr_top3'].split('|') == ['시험법 제12조', '시험법 제11조', '시험법 제10조']
    assert row['dec_attached'].split('|') == ['시험법 시행규칙 제3조', '시험법 시행령 제1조']


def test_decree_retrieval_records_candidates_without_extra_calls(candidate_app, tmp_path):
    app = candidate_app
    path = tmp_path / 'dqretrieval.csv'
    questions = pd.DataFrame(
        [{'id': 'a', 'question': '질문', 'article_id': '시험법 시행령 제1조', 'question_type': 'keyword'}]
    )

    ev.run_decree_retrieval(app, questions, path)

    app.retriever.rank_all.assert_not_called()
    app.retriever.search.assert_called_once_with('질문', k=12)
    app.retriever.search_decrees.assert_called_once_with('질문', k=3)
    assert [call.args[2] for call in app.reranker.client.rerank.call_args_list] == [
        [f'법률 본문 {i}' for i in range(1, 13)],
        [f'하위법령 본문 {i}' for i in range(1, 4)],
    ]

    rows = pd.read_csv(path, **E)
    assert list(rows.columns) == [
        'id',
        'question_type',
        'gold',
        'top1_law',
        'in_cands',
        'emb_rank',
        'cand_rank',
        'attached',
        'n_att',
        'in_attached',
        'decree_rerank_sec',
        'decree_candidates',
    ]
    row = rows.iloc[0]
    assert (row['emb_rank'], row['cand_rank'], row['n_att']) == (1, 3, 2)
    assert row['attached'].split('|') == ['시험법 시행규칙 제3조', '시험법 시행령 제1조']
    assert json.loads(row['decree_candidates']) == [
        {'article_id': '시험법 시행규칙 제3조', 'emb_rank': 3, 'rr_rank': 1},
        {'article_id': '다른법 시행규칙 제2조', 'emb_rank': 2, 'rr_rank': 2},
        {'article_id': '시험법 시행령 제1조', 'emb_rank': 1, 'rr_rank': 3},
    ]


def test_retrieval_records_embedding_candidates_with_reranking_disabled(candidate_app, tmp_path):
    path = tmp_path / 'retrieval.csv'
    questions = pd.DataFrame([{'id': 'a', 'question': '질문', 'article_id': '시험법 제1조'}])

    ev.run_retrieval(candidate_app, questions, path, rerank=False)

    rows = pd.read_csv(path, **E)
    assert list(rows.columns) == ['id', 'emb_rank', 'emb_top10']
    assert len(rows.loc[0, 'emb_top10'].split('|')) == 10
    candidate_app.retriever.rank_all.assert_called_once()
    candidate_app.retriever.search.assert_called_once_with('질문', k=10)
    candidate_app.reranker.client.rerank.assert_not_called()


def test_retrieval_requires_a_fresh_tag_before_calling_inference(candidate_app, tmp_path):
    path = tmp_path / 'retrieval.csv'
    legacy = b'id,emb_rank,rr_rank\na,1,1\n'
    path.write_bytes(legacy)
    questions = pd.DataFrame([{'id': 'a', 'question': '질문', 'article_id': '시험법 제1조'}])

    with pytest.raises(SystemExit, match='다른 --tag'):
        ev.run_retrieval(candidate_app, questions, path)

    candidate_app.retriever.rank_all.assert_not_called()
    candidate_app.reranker.client.rerank.assert_not_called()
    assert path.read_bytes() == legacy


def test_decree_retrieval_records_embedding_rank_before_reranking(tmp_path, monkeypatch):
    gold = '가법 시행령 제1조'
    other = '나법 시행령 제2조'
    dq = pd.DataFrame(
        {
            'id': ['a', 'b'],
            'question': ['질문', '다른 질문'],
            'article_id': [gold, other],
            'question_type': ['keyword'] * 2,
        }
    )

    def retrieve(app, question, k, st):
        candidate = {'law': '가법 시행령', 'article_id': '제1조', 'emb_rank': 4}
        st.update(decree_candidates=[candidate], decree_rerank=0.1)
        return [{'law': '가법'}], [candidate]

    monkeypatch.setattr(service, 'retrieve', retrieve)
    path = tmp_path / 'dqretrieval.csv'
    ev.run_decree_retrieval(None, dq, path)
    ev.run_decree_retrieval(None, dq, path)
    rows = pd.read_csv(path, **E)
    assert rows['id'].tolist() == ['a', 'b']
    assert rows['emb_rank'].tolist() == [4, 999]
    assert rows['cand_rank'].tolist() == [1, 999]
    assert rows['in_attached'].tolist() == [True, False]


def test_decree_retrieval_requires_a_fresh_tag_for_legacy_csv(tmp_path):
    path = tmp_path / 'dqretrieval.csv'
    legacy = b'id,emb_rank,cand_rank\nold,2,1\n'
    path.write_bytes(legacy)
    questions = pd.DataFrame(
        [{'id': 'old', 'question': '질문', 'article_id': '시험법 시행령 제1조', 'question_type': 'keyword'}]
    )
    with pytest.raises(SystemExit, match='다른 --tag'):
        ev.run_decree_retrieval(None, questions, path)
    assert path.read_bytes() == legacy


def test_summary_attach_rate_by_number_of_attachments(tmp_path, monkeypatch):
    """The attached list is sorted by score, so its first k equal the attachments for 'attachment count k': gold coverage and other-law share for k=1..max."""
    monkeypatch.setattr(ev, 'OUT', tmp_path)
    gold = '가법 시행령 제1조'
    pd.DataFrame(
        {
            'id': ['a', 'b'],
            'question_type': ['keyword', 'keyword'],
            'gold': [gold, gold],
            'in_cands': [True, True],
            'attached': [f'{gold}|나법 시행령 제2조', f'나법 시행령 제2조|{gold}'],
            'n_att': [2, 2],
            'in_attached': [True, True],
            'decree_rerank_sec': [1.0, 1.0],
        }
    ).to_csv(tmp_path / 'dqretrieval_x.csv', index=False, **E)
    s = ev.summarize('x', pd.DataFrame(columns=['id', 'eval_cat', 'article_id']))
    got = {(r.section, r.group, r.metric): r.value for r in s.itertuples()}
    assert got[('하위법령 첨부 수', 'k=1', '정답 하위법령 첨부율')] == 0.5
    assert got[('하위법령 첨부 수', 'k=2', '정답 하위법령 첨부율')] == 1.0
    assert got[('하위법령 첨부 수', 'k=1', '첨부 중 다른 법 비율')] == 0.5


@pytest.mark.parametrize('external', [False, True])
@pytest.mark.parametrize('mlx_lm_version', ['0.31.2', None])
@pytest.mark.parametrize('revision', ['generation-rev', None])
def test_run_metadata_reads_generation_revision_from_separate_server(monkeypatch, external, mlx_lm_version, revision):
    app = fake_app()
    app.llm_mode = 'external' if external else 'api'
    generation_client = object()
    retrieval_models = [{'id': app.profile.emb_model, 'type': 'embedding', 'revision': 'embedding-rev'}]
    app.retriever.encoder = types.SimpleNamespace(client=types.SimpleNamespace(models=lambda: retrieval_models))
    monkeypatch.setattr(Bot, 'client', generation_client, raising=False)
    calls = []

    def generation_models(client):
        assert client is generation_client
        calls.append(client)
        return [{'id': app.profile.model.model, 'revision': revision, 'mlx_lm_version': mlx_lm_version}]

    monkeypatch.setattr(service, 'generation_models', generation_models)
    monkeypatch.setattr(ev, 'git_state', lambda: ('commit', False))
    metadata = ev.run_meta(app, 'val', 1, ['answers'])
    assert metadata['info'] == {'models': retrieval_models}
    assert metadata['generation'] == {
        'id': app.profile.model.model,
        'revision': None if external else revision,
    }
    assert metadata['generation_server_mlx_lm_version'] == (None if external else mlx_lm_version)
    assert len(calls) == (0 if external else 1)


def test_run_metadata_records_generation_discovery_failure(monkeypatch):
    app = fake_app()
    app.llm_mode = 'api'
    monkeypatch.setattr(Bot, 'client', object(), raising=False)

    def generation_models(client):
        raise ValueError('Invalid model metadata')

    monkeypatch.setattr(service, 'generation_models', generation_models)
    monkeypatch.setattr(ev, 'git_state', lambda: ('commit', False))
    metadata = ev.run_meta(app, 'val', 1, ['answers'])
    assert metadata['generation'] == {'error': 'ValueError'}
    assert metadata['generation_server_mlx_lm_version'] is None
