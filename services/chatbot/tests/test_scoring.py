"""Regression tests for the scorer (score_answers) and refusal detection (refusal).

Reads the trimmed evaluation data (fixtures/eval_data; data/ for `dataset` tests) and the recorded result copies
(fixtures/recorded_results) without modifying them; no model needed.
"""

import json
from pathlib import Path

import pandas as pd
import pytest

from lawbot.paths import DATA, EVAL
from lawbot_tools.refusal import cited_articles, conclusion, is_refusal
from lawbot_tools.score_answers import cite_ok, cite_strict, norm, score_one, term_in

RECORDED = Path(__file__).with_name('fixtures') / 'recorded_results'

ANSWER = (
    '【결론】\n수습 기간에도 해고 예고를 해야 합니다.\n\n'
    '【근거 조문】\n근로기준법 제26조(해고의 예고)\n\n'
    '【설명】\n- 30일 전에 예고해야 합니다.\n\n【참고】\n- 1350 상담'
)
REFUSAL = (
    '【결론】\n제공된 조문만으로는 질문에 대한 근거를 확인할 수 없습니다.\n\n'
    '【근거 조문】\n해당 없음 (제공된 조문: 제69조(근로시간), 제11조(적용 범위))\n\n'
    '【설명】\n- 관련 규정이 아닙니다.'
)


@pytest.fixture
def ev(eval_data):
    return pd.read_csv(eval_data / EVAL.relative_to(DATA), encoding='utf-8-sig', dtype=str)


def results(name):
    return pd.read_csv(RECORDED / name, encoding='utf-8-sig')


# refusal detection
def test_refusal_detected_in_conclusion():
    assert is_refusal(REFUSAL)
    assert not is_refusal(ANSWER)


def test_refusal_phrase_outside_conclusion_is_not_refusal():
    answer = ANSWER.replace('- 1350 상담', '- 사실관계는 확인할 수 없으므로 상담하세요.')
    assert not is_refusal(answer)


def test_conclusion_falls_back_to_first_150_chars():
    plain = '가' * 200 + '확인할 수 없습니다'
    assert conclusion(plain) == '가' * 150
    assert not is_refusal(plain)
    assert is_refusal('근거를 확인할 수 없습니다.')


def test_cited_articles():
    assert cited_articles(ANSWER) == ['제26조']
    assert cited_articles('【근거 조문】\n제43조, 제43조의2\n【설명】') == ['제43조', '제43조의2']
    assert cited_articles(REFUSAL) == []  # '해당 없음 (제공된 조문: …)' is not a citation
    assert cited_articles('근거 조문 표시 없음 제26조') == []


@pytest.mark.parametrize(
    ('name', 'count', 'key'), [('refusal_v1_4bit.csv', 200, ['test', 'id']), ('oos_v1_4bit.csv', 82, ['id'])]
)
def test_refusal_rule_matches_recorded_results(name, count, key):
    # the verdicts behind the v1 refusal-rate figures must be reproduced exactly with the current rules
    o = results(name)
    assert len(o) == count and not o.duplicated(key).any()
    assert (o['answer'].fillna('').map(is_refusal) == o['refusal']).all()


# scorer units
def test_norm():
    assert norm(' 1,000 원 ㆍ 수당\n') == '1000원·수당'


def test_term_in_number_boundary():
    assert term_in('3년', norm('3년간 보존'))
    assert not term_in('3년', norm('13년간 보존'))
    assert not term_in('3년', norm('1.3년'))
    assert not term_in('', '아무거나')


@pytest.mark.parametrize(
    'article,text,ok',
    [
        ('제43조', '근로기준법 제43조(임금 지급)', True),
        ('제43조', '근로기준법 제43조의2(체불사업주 명단 공개)', False),
        ('제43조', '제143조', False),
        ('제43조의2', '제43조의2', True),
        ('제43조의2', '제43조의20', False),
        ('제43조의2', '제43조', False),
        # the same article despite spacing, paragraphs or particles; '의' + number makes a different article
        ('제43조', '제 43 조 ② 임금은', True),
        ('제43조', '제43조제2항', True),
        ('제43조', '제43조의 규정에 따라', True),
        ('제43조', '제43조 의2', False),
        ('제43조', '제43조의2제1항', False),
        ('제76조의2', '제76조의 2(직장 내 괴롭힘의 금지)', True),
        ('제76조의2', '제76조의3', False),
        ('제2조', '제12조, 제20조, 제2조의2', False),
        ('제43조', '43조', False),  # numbers without '제' are not citations
    ],
)
def test_cite_ok_distinguishes_similar_numbers(article, text, ok):
    assert cite_ok(article, norm(text)) is ok


def test_cite_ok_known_limit_other_law_same_number():
    # known limitation: the same number in another law also counts as gold (the law name is not checked)
    assert cite_ok('제34조', norm('근로자퇴직급여 보장법 제34조'))


def test_refusal_listing_gold_article_is_not_citation(ev):
    # a gold number inside '해당 없음 (제공된 조문: …)' of a refusal is not a citation
    r = ev.set_index('id').loc['Q0818'].copy()  # gold Article 43
    answer = (
        '【결론】\n제공된 조문만으로는 질문에 대한 근거를 확인할 수 없습니다.\n\n'
        '【근거 조문】\n해당 없음 (제공된 조문: 제40조(취업 방해의 금지), 제43조(임금 지급))\n\n'
        '【설명】\n- 임금 지급 관련 규정이 아닙니다.'
    )
    s = score_one(r, answer)
    assert s['cite_ok'] == 0 and s['cite_strict'] == 0 and s['total'] == 0.0


@pytest.mark.parametrize(
    'gold,basis,conf,ok',
    [
        ('제43조', '제43조(임금 지급)', None, True),
        ('제43조', '제43조, 제17조', None, True),  # citing unrelated articles as well is allowed
        ('제43조', '제43조, 제43조의2', None, False),  # also cites an article with a similar number
        ('제43조', '제43조의2', None, False),
        ('제56조', '제55조, 제60조', '제55조;제60조', False),  # only confusable articles, no gold
        ('제56조', '제56조, 제55조', '제55조', False),  # gold + confusable article
        ('제56조', '제56조', '제55조', True),
    ],
)
def test_cite_strict(gold, basis, conf, ok):
    answer = f'【결론】\n결론\n\n【근거 조문】\n{basis}\n\n【설명】\n- 제43조의2와 제55조는 다른 조문입니다.'
    assert cite_strict(gold, conf, answer) is ok


def test_cite_strict_ignores_mentions_outside_basis():
    # mentioning the gold article only in 【설명】 satisfies cite_ok but not cite_strict
    answer = '【결론】\n결론\n\n【근거 조문】\n제43조의2\n\n【설명】\n- 제43조와 다릅니다.'
    assert cite_ok('제43조', norm(answer))
    assert not cite_strict('제43조', None, answer)


def test_score_one_penalties(ev):
    r = ev.iloc[0].copy()  # Article 1 (Purpose)
    ref = r['reference_answer']
    assert score_one(r, ref)['total'] == 1.0
    no_cite = score_one(r, ref.replace('제1조', '제2조'))
    assert no_cite['cite_ok'] == 0 and no_cite['total'] == 0.0
    r['must_not_include'] = json.dumps(['국민경제'], ensure_ascii=False)
    banned = score_one(r, ref)
    assert banned['must_not_ok'] == 0 and banned['total'] == 0.5
    empty = score_one(ev.iloc[0], '')
    assert empty['total'] == 0.0 and empty['groups_hit'] == 0


# data and result regression
@pytest.mark.dataset
def test_reference_answers_score_full_marks(ev):
    # the reference answers in the evaluation file score 1.0 on all 650 questions
    assert len(ev) == 650
    scores = [score_one(r, r['reference_answer'])['total'] for _, r in ev.iterrows()]
    assert min(scores) == 1.0
    assert not ev['reference_answer'].map(is_refusal).any()


@pytest.mark.parametrize(
    'name', ['scored_sllm_mlx_4bit.csv', 'scored_oracle_4bit.csv', 'scored_sllm_mlx_4bit_hybrid.csv']
)
def test_scorer_reproduces_recorded_scores(ev, name):
    o = results(name).fillna({'answer': ''})
    assert len(o) == 100 and o['id'].is_unique
    gold = ev.set_index('id')
    for _, r in o.iterrows():
        s = score_one(gold.loc[r['id']], r['answer'])
        assert s['total'] == pytest.approx(r['total']), r['id']
        assert s['cite_ok'] == r['cite_ok'], r['id']
        assert s['cite_strict'] == r['cite_strict'], r['id']


@pytest.mark.parametrize(
    'name,qid,cite,strict,total',
    [
        ('scored_sllm_mlx_4bit.csv', 'Q1730', 0, 0, 0.0),  # cites gold Articles 76-2 and 76-3
        ('scored_oracle_4bit.csv', 'Q1730', 0, 0, 0.0),
        # refusal with the gold article in the provided-article list (0.33 before the fix)
        ('scored_oracle_4bit.csv', 'Q0989', 0, 0, 0.0),
        # refusal with the gold article in the provided-article list (0.5 before the fix)
        ('scored_oracle_4bit.csv', 'Q0818', 0, 0, 0.0),
        # cites gold Article 110 together with the confusable Article 53
        ('scored_oracle_4bit.csv', 'Q2464', 1, 0, 1.0),
    ],
)
def test_recorded_citation_edge_cases(ev, name, qid, cite, strict, total):
    # rescore saved answers with the current scoring code to pin the scores of edge cases
    answer = results(name).fillna({'answer': ''}).set_index('id').loc[qid, 'answer']
    s = score_one(ev.set_index('id').loc[qid], answer)
    assert (s['cite_ok'], s['cite_strict'], s['total']) == (cite, strict, total)
