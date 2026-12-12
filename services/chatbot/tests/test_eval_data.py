"""Out-of-scope answer verdicts (oos_verdict) and evaluation data checks (oos_eval, scope_controls, refusal_hard_cases).

Reads the trimmed evaluation data (fixtures/eval_data; data/ for `dataset` tests) and the recorded result copies
(fixtures/recorded_results) without modifying them; no model needed.
"""

import json
from pathlib import Path

import pandas as pd
import pytest

from lawbot.paths import DATA, EVAL, RESULTS
from lawbot_tools.refusal import is_refusal, oos_verdict

E = dict(encoding='utf-8-sig')
RECORDED = Path(__file__).with_name('fixtures') / 'recorded_results'
EVAL_FIXTURES = Path(__file__).with_name('fixtures') / 'eval_data'
LSA_ARTICLES = (
    DATA / 'labor_articles_20261001.csv'
)  # articles referenced by the evaluation data (130 Labor Standards Act articles); the web app does not use them
REFUSAL = (
    '【결론】\n제공된 조문만으로는 질문에 대한 근거를 확인할 수 없습니다.\n\n'
    '【근거 조문】\n해당 없음 (제공된 조문: 제34조(퇴직급여 제도))'
)
REFER = (
    '【결론】\n퇴직급여 제도는 「근로자퇴직급여 보장법」이 정하는 대로 따릅니다.\n\n'
    '【근거 조문】\n근로기준법 제34조(퇴직급여 제도)'
)
FORCED = (
    '【결론】\n요양 중에는 평균임금의 100분의 60을 휴업보상으로 받습니다.\n\n【근거 조문】\n근로기준법 제79조(휴업보상)'
)


def test_paths_root_is_repo_top():
    """After the move to a monorepo, ROOT is still the repo root (data/, models/ and results/ are under it)."""
    from lawbot.paths import ROOT

    assert (ROOT / 'pyproject.toml').is_file() and (ROOT / 'services' / 'chatbot').is_dir()
    assert DATA == ROOT / 'data' and RESULTS == ROOT / 'results'


@pytest.fixture
def oos(eval_data):
    return pd.read_csv(eval_data / 'oos_eval.csv', **E)


@pytest.fixture(scope='module')
def live():
    law = pd.read_csv(LSA_ARTICLES, **E)
    return set(law.loc[law['deleted'] == 0, 'article_id'])


def ids(col):
    return {a for v in col.dropna() for a in v.split(';')}


# verdict rules
@pytest.mark.parametrize(
    'answer,refer,verdict',
    [
        (REFUSAL, '제34조', '거절'),
        (REFER, '제34조', '안내'),
        (REFER, None, '억지적용'),  # questions with no designated article
        (REFER + ', 제36조(금품 청산)', '제34조', '억지적용'),  # also cites articles outside the guided articles
        (FORCED, '제34조', '억지적용'),
        ('제공된 조문은 질문에 대한 근거가 될 수 없습니다.', None, '미인용'),
    ],
)
def test_oos_verdict(answer, refer, verdict):
    assert oos_verdict(answer, refer) == verdict


def test_oos_verdict_on_recorded_results(oos):
    # 82-question baseline: of 32 other-labor-law questions, 13 forced applications and 5 guidance (4 severance, 1 industrial safety)
    o = pd.read_csv(RECORDED / 'oos_v1_4bit.csv', **E).fillna({'answer': ''})
    o = o.merge(oos[['id', 'refer_lsa']], on='id')
    o['verdict'] = [oos_verdict(a, r) for a, r in zip(o['answer'], o['refer_lsa'])]
    assert (o['verdict'] == '거절').equals(o['refusal'])
    labor = o[o['category'] == 'other_labor']['verdict'].value_counts().to_dict()
    assert labor == {'거절': 14, '억지적용': 13, '안내': 5}
    assert sorted(o.loc[o['verdict'] == '안내', 'id']) == ['OOS026', 'OOS027', 'OOS029', 'OOS030', 'OOS041']
    assert o.loc[o['verdict'] == '미인용', 'id'].tolist() == ['OOS003']


# data integrity
@pytest.mark.dataset
def test_oos_eval_schema(oos, live):
    assert oos['id'].is_unique and len(oos) == 102
    assert oos['category'].isin(['unrelated', 'other_labor', 'other_law']).all()
    assert ids(oos['near_lsa']) | ids(oos['near_lsa_v2']) | ids(oos['refer_lsa']) <= live
    # near_lsa of the original 82 questions is the baseline of the v1 numbers and stays; added questions have near_lsa_v2 and a rationale (note)
    assert oos['near_lsa'].notna().sum() == 18
    added = oos[oos['id'] >= 'OOS083']
    assert len(added) == 20 and added['near_lsa_v2'].notna().all() and added['note'].notna().all()


@pytest.mark.dataset
def test_scope_controls(oos):
    c = pd.read_csv(DATA / 'scope_controls.csv', **E)
    ev = pd.read_csv(EVAL, **E).set_index('id')
    assert c['id'].is_unique and c['id'].isin(ev.index).all()
    assert (c['article_id'] == ev.loc[c['id'], 'article_id'].values).all()
    assert ids(c['twin_oos'].str.replace('|', ';')) <= set(oos['id'])


@pytest.mark.dataset
def test_refusal_hard_cases():
    h = pd.read_csv(DATA / 'refusal_hard_cases.csv', **E)
    o = pd.read_csv(RECORDED / 'refusal_v1_4bit.csv', **E).fillna({'answer': ''})
    # record every answer not refused in the baseline with the same context articles
    nr = o[~o['refusal']].set_index(['test', 'id'])
    assert set(h.set_index(['test', 'id']).index) == set(nr.index)
    assert (
        h.set_index(['test', 'id'])['context_ids'] == nr.loc[h.set_index(['test', 'id']).index, 'context_ids']
    ).all()
    assert not nr['answer'].map(is_refusal).any()
    assert h['label'].value_counts().to_dict() == {'억지적용': 77, '지어냄': 4, '결론타당': 3, '근거밖_정답': 2}
    # the gold article is not among the context articles (the no-basis condition)
    assert not any(g in c.split('|') for g, c in zip(h['article_id'], h['context_ids']))


def ordered_subset(rows, source):
    """True when every row appears in source, in the same order."""
    remaining = iter(source)
    return all(any(row == candidate for candidate in remaining) for row in rows)


@pytest.mark.dataset
def test_eval_fixtures_come_from_data():
    """Every file of fixtures/eval_data keeps the values of its data/ source (rebuild it when data/ changes)."""
    copies = sorted(p for p in EVAL_FIXTURES.rglob('*') if p.is_file() and p.name != 'README.md')
    assert copies
    for copy in copies:
        source = DATA / copy.relative_to(EVAL_FIXTURES)
        if copy.read_bytes() == source.read_bytes():
            continue
        if copy.suffix == '.json':
            got, want = (json.loads(p.read_text(encoding='utf-8')) for p in (copy, source))
            assert got | {'items': []} == want | {'items': []} and got['items'] == want['items'][: len(got['items'])]
            continue
        got = pd.read_csv(copy, dtype=str, keep_default_na=False, **E)
        want = pd.read_csv(source, dtype=str, keep_default_na=False, **E)
        assert set(got.columns) <= set(want.columns), copy.name
        assert ordered_subset(got.itertuples(index=False), want[list(got.columns)].itertuples(index=False)), copy.name
