"""Rerank embedding top candidates with the model server's reranker (Qwen3-Reranker-4B, /v1/rerank).

The model server scores (prompt, token truncation, P(yes)) exactly as the experiment notebook did. This module
sends the task instruction (TASK) and sorts by descending score (ties by embedding rank, the same rank_order
as the decree filter).
"""

from typing import cast

from lawbot.consult_trace import capture_call, current
from lawbot.decree import rank_order
from lawbot.hits import Hit

# task instruction copied verbatim from the reranker experiment (changing it breaks comparison with those results)
TASK = 'Given a Korean labor-law question, retrieve the statutory article that directly provides the legal basis for answering it.'
CANDIDATES = 10


class Reranker:
    """Rerank retrieval hits with the model server's reranker."""

    def __init__(self, client, model, candidates=CANDIDATES, timeout=None):
        self.client, self.model, self.candidates = client, model, candidates
        self.timeout = timeout  # time limit for calls while answering (api_client.request_timeout)

    def score(self, question, docs):
        """Return P(yes) per document. Values outside 0-1 (NaN etc.) make the ranking unreliable, so they raise (the server checks too)."""
        with capture_call() as capture:
            scores = self.client.rerank(self.model, question, docs, TASK, timeout=self.timeout)
            bad = [i for i, s in enumerate(scores) if not (isinstance(s, (int, float)) and 0.0 <= s <= 1.0)]
            if bad:
                capture.invalid('invalid_rerank_score')
                raise RuntimeError(f'리랭커 점수가 올바르지 않습니다 (후보 {bad}): {[scores[i] for i in bad]}')
        return scores

    def rerank(self, question: str, candidates: list[Hit], top_k: int = 3) -> list[Hit]:
        """Retriever.search hits (list of dicts, embedding order) -> top_k after reranking.

        Each article dict is copied unchanged with only rerank_score (P(yes)) and emb_rank (embedding rank,
        from 1) added.
        """
        if not isinstance(question, str) or not question.strip():
            raise ValueError('질문이 비어 있습니다')
        if not isinstance(top_k, int) or top_k < 1:
            raise ValueError(f'top_k는 1 이상의 정수: {top_k!r}')
        if not candidates or not all(isinstance(c, dict) and isinstance(c.get('doc'), str) for c in candidates):
            raise ValueError('후보는 doc 문자열을 가진 검색 결과 dict 목록이어야 합니다')
        scores = self.score(question, [c['doc'] for c in candidates])
        ranking = rank_order(scores)
        if (trace := current()) is not None and trace.stages and trace.stages[-1].stage == 'rerank':
            trace.stages[-1].result['ranked'] = [
                {
                    'law': candidates[i]['law'],
                    'article_id': candidates[i]['article_id'],
                    'score': scores[i],
                    'emb_rank': i + 1,
                }
                for i in ranking
            ]
        return [cast(Hit, candidates[i] | {'rerank_score': scores[i], 'emb_rank': i + 1}) for i in ranking[:top_k]]
