"""Shapes of the dicts passed around inside the web app (TypedDict: plain dicts at runtime, type checks only).

Retrieved hits are stored as is in feedback JSON and evaluation CSVs, so they stay dicts.
"""

from typing import Any, NotRequired, TypedDict


class Hit(TypedDict):
    """A ranked result or a model-only definition excerpt."""

    law: str  # '근로기준법'; decrees are '근로기준법 시행령'
    article_id: str  # '제26조'
    title: str
    doc: str  # search document string '근로기준법 제26조(해고의 예고)\n본문'
    score: NotRequired[float]  # Cosine similarity; definition excerpts are not ranked.
    rerank_score: NotRequired[float]  # reranker P(yes) (when the reranker is on)
    emb_rank: NotRequired[int]  # embedding rank before reranking (from 1)
    kind: NotRequired[str]  # decrees only: '시행령' or '시행규칙'
    parent_law: NotRequired[str]  # decrees only: '근로기준법'
    definition_item: NotRequired[str]  # Item number for a model-only definition excerpt.


class Clarification(TypedDict):
    ask: bool
    missing: list[str]
    question: str


class ClarifyAttempt(TypedDict):
    messages: list[dict[str, str]]
    raw: str | None
    parsed: Clarification | None
    retry: bool
    finish: str | None
    error: str | None


class Timing(TypedDict, total=False):
    """Measurements ``st`` of service.ask (seconds, tokens, verdicts); read by the request log, the metrics line and feedback records."""

    model: str
    request_id: str
    load: float | None
    search: float
    rerank: float
    decree_search: float
    decree_rerank: float
    decree_candidates: list[Hit]
    n_decree: int
    n_definitions: int
    ttft: float
    first_text: float
    total: float
    tps: float | None
    prompt_tokens: int | None
    prompt_tps: float | None
    gen_tokens: int | None
    peak_gb: float | None
    finish: str | None
    answer_verdict: str
    refused: bool
    n_cited: int
    _stage: str  # identifies the failing stage (internal)
    _system: str | None
    call_counts: dict[str, int]
    _calculation: dict[str, Any]
    calculation_metrics: dict
    clarify_metrics: dict[str, Any]
    _clarify_attempts: list[ClarifyAttempt]
    _writer_messages: list[dict[str, str]]
    _provided_hits: list[Hit]
    failure: dict[str, Any]
    trace_status: str
    trace_error: str
