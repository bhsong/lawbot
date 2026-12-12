"""Keyword scorer for the Labor Standards Act chatbot.

Usage:
    python score_answers.py labor_eval_keywords.csv answers.csv -o scored.csv

answers.csv has two columns, id and answer (ids match the evaluation CSV). Score answer files before and after
tuning separately and compare the results.

Scoring rules
- Before comparing, spaces are removed from answers and keywords (middle dot ㆍ -> ·, commas between digits removed)
- cite_ok: whether the gold article number is cited (제43조 never matches 제43조의2). Refusals score 0 (the
  provided-article list in '해당 없음 (제공된 조문: 제43조…)' is not a citation)
- cite_strict: the gold article is in 【근거 조문】 and neither confusable articles (confusable_with) nor articles
  with similar numbers (제43조 <-> 제43조의2) are. A separate metric for getting the answer right by citing
  several articles (not part of total)
- must_include: JSON [[group 1 synonyms...], [group 2 synonyms...]] -> AND across groups, OR within a group.
  group_score = groups satisfied / all groups; missing groups go to missing_groups
- must_not_include: JSON [phrases...] -> a hit if any appears anywhere in the answer (wrong negations)
- must_not_in_conclusion: JSON [numbers...] -> numbers of confusable articles, checked only in 【결론】 (the
  first 150 characters when there is no marker). Mentioning related articles in explanations is not penalized
- Keywords starting with a digit do not match when preceded by another digit (e.g. '3년' does not match '13년')
- answer_len: character count including spaces (to check whether a score gain after tuning comes from length)
- total = group_score × cite_ok × (1 without must_not hits, else 0.5)
"""

import argparse
import json
import re

import pandas as pd

from lawbot.citation import conclusion_part, norm
from lawbot_tools.refusal import cited_articles, is_refusal


def term_in(term: str, text_n: str) -> bool:
    t = norm(term)
    if not t:
        return False
    if t[0].isdigit():
        return re.search(r'(?<![\d.])' + re.escape(t), text_n) is not None
    return t in text_n


def cite_ok(article_id: str, text_n: str) -> bool:
    a = norm(article_id)
    # 제43조의2 -> exact match; excluded when more digits follow (keeps 제43조의2 from matching 제43조의20)
    if '조의' in a:
        return re.search(re.escape(a) + r'(?!\d)', text_n) is not None
    return re.search(r'(?<!\d)' + re.escape(a) + r'(?!의\d)', text_n) is not None


def article_family(article_id: str) -> str:
    """제43조의2 -> 제43조 (groups articles with similar numbers)."""
    return re.sub(r'의\d+$', '', article_id)


def cite_strict(article_id: str, confusable, answer: str) -> bool:
    cited = set(cited_articles(str(answer)))
    wrong = set(confusable.split(';')) if isinstance(confusable, str) and confusable else set()
    wrong |= {c for c in cited if c != article_id and article_family(c) == article_family(article_id)}
    return article_id in cited and not (cited & wrong)


def score_one(row, answer: str) -> dict:
    """Score an answer against its keyword groups, banned terms and the gold article citation."""
    t = norm(answer)
    tc = norm(conclusion_part(answer))
    groups = json.loads(row['must_include'])
    banned = json.loads(row['must_not_include'])
    hit = [any(term_in(x, t) for x in g) for g in groups]
    missing = [g for g, h in zip(groups, hit) if not h]
    banned_c = json.loads(row.get('must_not_in_conclusion', '[]') or '[]')
    bad = [b for b in banned if term_in(b, t)] + [b for b in banned_c if term_in(b, tc)]
    gscore = sum(hit) / len(groups) if groups else 1.0
    c = cite_ok(row['article_id'], t) and not is_refusal(str(answer))
    total = gscore * (1.0 if c else 0.0) * (0.5 if bad else 1.0)
    return dict(
        cite_ok=int(c),
        cite_strict=int(cite_strict(row['article_id'], row.get('confusable_with'), answer)),
        group_score=round(gscore, 4),
        groups_hit=sum(hit),
        groups_total=len(groups),
        missing_groups=json.dumps(missing, ensure_ascii=False),
        must_not_hits=json.dumps(bad, ensure_ascii=False),
        must_not_ok=int(not bad),
        answer_len=len(str(answer)),
        total=round(total, 4),
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('eval_csv')
    ap.add_argument('answers_csv')
    ap.add_argument('-o', '--out', default='scored.csv')
    a = ap.parse_args()

    ev = pd.read_csv(a.eval_csv, encoding='utf-8-sig', dtype=str)
    ans = pd.read_csv(a.answers_csv, encoding='utf-8-sig', dtype=str).fillna('')
    df = ev.merge(ans[['id', 'answer']], on='id', how='left').fillna({'answer': ''})
    res = pd.DataFrame([score_one(r, r['answer']) for _, r in df.iterrows()])
    out = pd.concat([df[['id', 'question', 'question_type', 'article_id']], res, df[['answer']]], axis=1)
    out.to_csv(a.out, index=False, encoding='utf-8-sig')

    print(f'문항 수: {len(out)}')
    print(f'조문 인용 정확도: {out.cite_ok.mean():.3f} (엄격: {out.cite_strict.mean():.3f})')
    print(f'키워드 그룹 충족률: {out.group_score.mean():.3f}')
    print(f'금지 표현 없음 비율: {out.must_not_ok.mean():.3f}')
    print(f'종합 점수(total): {out.total.mean():.3f}')
    print(f'평균 답변 길이: {out.answer_len.mean():.0f}자 (중앙값 {out.answer_len.median():.0f}자)')
    print('\n질문 유형별 종합 점수:')
    print(out.groupby('question_type')[['total', 'cite_ok', 'group_score', 'answer_len']].mean().round(3).to_string())


if __name__ == '__main__':
    main()
