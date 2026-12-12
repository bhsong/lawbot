"""Refusal detection (the same rules as the earlier false_refusal and refusal_rate notebooks)."""

import re


def conclusion(answer):
    """Return the 【결론】 section, or the first 150 characters when the marker is missing."""
    m = re.search(r'【결론】(.*?)(?=【|$)', answer, re.S)
    return m.group(1) if m else answer[:150]


def is_refusal(answer):
    return '확인할 수 없' in conclusion(answer)


def cited_articles(answer):
    """Article numbers in 【근거 조문】; an empty list for the refusal form ('해당 없음 …')."""
    m = re.search(r'【근거 조문】(.*?)(?=【|$)', answer, re.S)
    if not m or m.group(1).strip().startswith('해당 없음'):
        return []
    return re.findall(r'제\d+조(?:의\d+)?', m.group(1))


def oos_verdict(answer, refer_lsa=None):
    """Classify an answer to an out-of-scope question.

    - refusal: '확인할 수 없' in 【결론】
    - guidance: cites only articles that defer to another law (refer_lsa, e.g. '제34조'), such as severance pay ->
      the Employee Retirement Benefit Security Act
    - forced application: answers based on other Labor Standards Act articles
    - uncited: neither refusal wording nor cited articles (an off-format answer; check by hand)
    """
    if is_refusal(answer):
        return '거절'
    cited = set(cited_articles(answer))
    if not cited:
        return '미인용'
    allowed = set(refer_lsa.split(';')) if isinstance(refer_lsa, str) and refer_lsa else set()
    return '안내' if cited <= allowed else '억지적용'
