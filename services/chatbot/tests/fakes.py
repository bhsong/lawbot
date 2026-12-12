"""Fake retriever, answer model and model server client for web app tests.

Shared by test_pipeline.py (same process) and integration_server.py (separate server process).
"""

import os
import types

import httpx
import numpy as np

HITS = [
    {
        'article_id': '제26조',
        'title': '해고의 예고',
        'score': 0.91234,
        'doc': '근로기준법 제26조(해고의 예고)\n사용자는 근로자를 해고하려면 적어도 30일 전에 예고를 하여야 한다.',
        'law': '근로기준법',
    },
    {
        'article_id': '제36조',
        'title': '금품 청산',
        'score': 0.5,
        'doc': '근로기준법 제36조(금품 청산)\n사용자는 근로자가 사망 또는 퇴직한 경우에는 14일 이내에 지급하여야 한다.',
        'law': '근로기준법',
    },
]


class FakeRetriever:
    created = 0
    ids = [h['article_id'] for h in HITS]
    laws = [h['law'] for h in HITS]
    titles = [h['title'] for h in HITS]
    kinds = ['법률'] * len(HITS)
    docs = [h['doc'] for h in HITS]

    def __init__(self, *args, **kw):  # records the paths and settings passed by service.load_app
        FakeRetriever.created += 1
        self.args = (args, kw)

    def search(self, query, k=3):
        self.query = query
        return HITS[:k]


class FakeLLM:
    created = 0
    chunks = ['【결론】', '예고해야', ' 합니다.']

    def __init__(self, path, client=None, **kw):
        FakeLLM.created += 1
        self.path, self.client, self.kw = path, client, kw
        self.system = kw.get('system')

    def stream(self, question, hits, system=None):
        self.args = (question, hits)
        for c in FakeLLM.chunks:
            if isinstance(c, Exception):
                raise c
            yield types.SimpleNamespace(text=c)


class FakeServerClient:
    """Embedding/rerank client fake; no generation models are served here."""

    available = None
    instances = []

    @classmethod
    def reset(cls):
        cls.available, cls.instances = None, []

    def __init__(self, url, token, http=None):
        self.url, self.token, self.calls = url, token, []
        FakeServerClient.instances.append(self)

    def ready(self, *, timeout=5):
        return True

    def models(self, *, timeout=None):
        if self.available is not None:
            return [dict(m) for m in self.available]
        from lawbot import deploy

        rr = os.environ.get('LAWBOT_RERANK_MODEL') or 'qwen3-reranker-4b'
        out = [{'id': rr, 'type': 'rerank', 'loaded': True}]
        p = deploy.get_profile()
        out.append({'id': p.emb_model, 'type': 'embedding', 'loaded': True})
        return out

    async def probe_ready(self, readiness):
        return None

    async def probe_models(self, readiness):
        await self.probe_ready(readiness)
        return self.models()

    def embed(self, model, texts, input_type='document', max_seq_length=None, timeout=None):
        """Bag-of-characters hash (more shared characters means higher similarity)."""
        self.calls.append(('embed', model, len(texts), input_type, max_seq_length))
        v = np.zeros((len(texts), 512), np.float32)
        for i, t in enumerate(texts):
            for ch in t:
                v[i, ord(ch) % 512] += 1
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)

    def rerank(self, model, query, documents, instruction=None, timeout=None):
        self.calls.append(('rerank', model, query, len(documents), instruction))
        return [1 / (1 + len(d)) for d in documents]


class FakeOpenAI:
    """Generation client fake with the external model-list contract."""

    available = None

    def __init__(self, **kw):
        self.kw = kw
        self.models = types.SimpleNamespace(list=self.list_models)
        self.closed = False

    def list_models(self, **kwargs):
        from lawbot import deploy

        models = self.available
        if models is None:
            profile = deploy.get_profile()
            models = [
                {
                    'id': profile.model.model,
                    'object': 'model',
                    'revision': 'synthetic-e2e',
                    'mlx_lm_version': '0.31.2',
                    'max_concurrent': 1,
                }
            ]
        return types.SimpleNamespace(
            data=[types.SimpleNamespace(**model, model_dump=lambda row=model: dict(row)) for model in models]
        )

    def close(self):
        self.closed = True


async def fake_generation_probe(readiness, url, token):
    return [row.model_dump() for row in FakeOpenAI().list_models().data]


def intercept_probes(monkeypatch, handler):
    async def request(client, method, url, *, headers, timeout, **kwargs):
        return handler(client.build_request(method, url, headers=headers, timeout=timeout))

    monkeypatch.setattr(httpx.AsyncClient, 'request', request)
