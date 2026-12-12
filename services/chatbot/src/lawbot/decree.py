"""Decree (enforcement decree and rule) attachment filter.

Shared by the web app, model server and evaluation; imports no model library. The rule is same1+other0.9,
chosen on val (tests/test_decree.py checks it against saved scores and contexts):

1. Sort decree candidates (top 10 by embedding) by reranker score, descending; ties keep the better
   embedding rank first (reranker.rank_order).
2. A candidate passes if its parent_law equals the law of the top reranked law article; candidates from
   other laws pass only when their score >= tau.
3. Keep the first k that pass. If none pass, nothing is attached (the prompt is then identical, character
   for character, to the three-law-article prompt).
"""

from lawbot.hits import Hit

LAW_KIND = '법률'


def rank_order(scores):
    """Return indices by descending score; equal scores keep input (embedding) order (used by reranker.rank_order)."""
    return sorted(range(len(scores)), key=lambda i: (-scores[i], i))


def is_decree(h: Hit) -> bool:
    """Return whether a hit dict is a decree (law hits have no kind, matching a web app with decrees off)."""
    return h.get('kind', LAW_KIND) != LAW_KIND


def attach(candidates: list[Hit], top1_law: str, tau: float, k: int) -> list[Hit]:
    """Reranked decree candidates (rerank_score, emb_rank, parent_law) -> dicts to attach (at most k, by score).

    ``top1_law``: law name of the top reranked law article (the law hit's ``law``).
    """
    # candidates are reranked decree hits with rerank_score, emb_rank and parent_law (a missing key raises KeyError)
    order = sorted(candidates, key=lambda c: (-c['rerank_score'], c['emb_rank']))  # pyright: ignore[reportTypedDictNotRequiredAccess]
    return [c for c in order if c['parent_law'] == top1_law or c['rerank_score'] >= tau][:k]  # pyright: ignore[reportTypedDictNotRequiredAccess]
