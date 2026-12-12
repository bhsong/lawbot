"""Served model list and residency.

Embedding/rerank models remain resident; api.py serializes inference on one worker.
"""

import time

from lawbot_common.logs import logger
from lawbot_model_server import revision

log = logger('lawbot_model_server', 'model-server')


class UnknownModel(LookupError):
    """Unknown model id or a model of another kind (404)."""


def default_loaders():
    """Loaders by kind. Model libraries are imported here for the first time (api.py and tests pass fake loaders)."""

    def embedding(path):
        from lawbot_model_server.embeddings import Embedder

        return Embedder(path)

    def rerank(path):
        from lawbot_model_server.rerank import Reranker

        return Reranker(path)

    return {'embedding': embedding, 'rerank': rerank}


class Registry:
    """Model entries of the server and the loaded models, with their revisions."""

    def __init__(self, entries, loaders=None):
        self.entries = {e.id: e for e in entries}
        self.loaders = loaders or default_loaders()
        self.revisions = {e.id: revision.fingerprint(e.path) for e in entries}  # once at startup (/v1/models)
        self.fixed = {}  # embedding and rerank id -> model

    def entry(self, model_id, kind):
        e = self.entries.get(model_id)
        if e is None or e.kind != kind:
            have = [i for i, x in self.entries.items() if x.kind == kind]
            raise UnknownModel(f'{kind} 모델이 아닙니다: {model_id!r} (서버의 {kind} 모델 {have})')
        return e

    def is_loaded(self, model_id):
        return model_id in self.fixed

    def load_fixed(self):
        """Load both embedding and rerank models (failures propagate and abort startup)."""
        for e in self.entries.values():
            t0 = time.perf_counter()
            self.fixed[e.id] = self.loaders[e.kind](e.path)
            log.info(f'{e.kind} {e.id} 불러오기 {time.perf_counter() - t0:.1f}초')

    def get(self, model_id, kind):
        """Return a resident model of the requested kind."""
        return self.fixed[self.entry(model_id, kind).id]

    def listing(self):
        """``data`` of /v1/models (OpenAI format plus extension fields type, loaded and revision)."""
        return [
            {
                'id': i,
                'object': 'model',
                'created': 0,
                'owned_by': 'lawbot',
                'type': e.kind,
                'loaded': self.is_loaded(i),
                'revision': self.revisions[i],
            }
            for i, e in self.entries.items()
        ]
