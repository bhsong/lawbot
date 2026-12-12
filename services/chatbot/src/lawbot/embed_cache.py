"""Article embedding cache: a web app restart does not re-embed every article (tens of seconds).

Key: embedding model id + max_seq + sha256 of all document strings (any one-character change to the article
CSV or document format gives a new key). To catch a model folder replaced under the same id, building the
cache also stores a check vector embedded from the first document alone; at startup that document is embedded
the same way (alone) and compared bit for bit, and a mismatch re-embeds everything and replaces the cache.
(An embedding of one document can differ in fp16 from the same row of a full batch, so like calls are
compared.) If the cache cannot be read or written, a warning is logged and every start embeds as before.
LAWBOT_EMBED_CACHE=0 disables it (lawbot.settings).
"""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import TypedDict
from zipfile import BadZipFile

import numpy as np

from lawbot.paths import ROOT
from lawbot_common.logs import logger

CACHE_DIR = ROOT / 'cache' / 'embeddings'  # cache/ in .gitignore
log = logger('lawbot', 'lawbot')


def _hash_documents(h, texts):
    for t in texts:
        h.update(t.encode('utf-8') + b'\0')
    return h.hexdigest()


def cache_key(model, max_seq, texts):
    return _hash_documents(hashlib.sha256(f'{model}\0{max_seq}\0'.encode()), texts)[:32]


class EmbeddingMeta(TypedDict):
    model_id: str
    model_revision: str | None
    max_seq: int
    dim: int
    n_docs: int
    docs_sha256: str


def embedding_metadata(model, max_seq, texts, vectors, revision) -> EmbeddingMeta:
    return EmbeddingMeta(
        model_id=model,
        model_revision=revision,
        max_seq=max_seq,
        dim=vectors.shape[1],
        n_docs=len(texts),
        docs_sha256=_hash_documents(hashlib.sha256(), texts),
    )


class EmbeddingCacheUnavailable(RuntimeError):
    """The requested index is not available for inference-free initialization."""


class EmbedCache:
    """On-disk cache of article embeddings, keyed by model, max_seq and texts, and checked with one probe vector."""

    def __init__(self, folder=CACHE_DIR, *, model_revision=None, read_only=False):
        self.folder = Path(folder)
        self.model_revision = model_revision
        self.read_only = read_only

    def encode(self, encoder, texts, max_seq):
        """Return the same float32 array as ``encoder.encode(texts, 'document', max_seq)``.

        On a cache hit only the single check vector is embedded.
        """
        texts = list(texts)
        path = self.folder / f'{cache_key(encoder.model, max_seq, texts)}.npz'
        if self.read_only:
            return self._verified_vectors(path, encoder.model, max_seq, texts)
        cached = self._read(path, len(texts))
        if cached is not None:
            vectors, probe = cached
            now = np.asarray(encoder.encode(texts[:1], 'document', max_seq), dtype=np.float32)
            if np.array_equal(now, probe):
                log.info(f'조문 임베딩 캐시 사용 ({len(texts)}개, {path.name[:12]}…)')
                return vectors
            log.warning(
                f'경고: 조문 임베딩 캐시의 확인용 벡터가 지금 모델과 달라 다시 임베딩합니다 ({path.name[:12]}…)'
            )
        vectors = np.asarray(encoder.encode(texts, 'document', max_seq), dtype=np.float32)
        probe = np.asarray(encoder.encode(texts[:1], 'document', max_seq), dtype=np.float32)
        meta = embedding_metadata(encoder.model, max_seq, texts, vectors, self.model_revision)
        self._write(path, vectors, probe, meta)
        return vectors

    def _verified_vectors(self, path, model, max_seq, texts):
        """Use model revision and document metadata; never probe or rewrite the index."""
        try:
            with np.load(path, allow_pickle=False) as cached:
                vectors = cached['vectors']
                meta = json.loads(cached['meta'].item())
        except OSError, ValueError, TypeError, KeyError, EOFError, BadZipFile:
            raise EmbeddingCacheUnavailable('No readable cached index') from None
        if (
            not self.model_revision
            or vectors.dtype != np.float32
            or vectors.ndim != 2
            or vectors.shape[0] != len(texts)
            or vectors.shape[1] == 0
            or meta != embedding_metadata(model, max_seq, texts, vectors, self.model_revision)
            or not np.isfinite(vectors).all()
        ):
            raise EmbeddingCacheUnavailable('Cached index is incompatible')
        return vectors

    def _read(self, path, n):
        if not path.is_file():
            return None
        try:
            with np.load(path) as z:
                vectors, probe = z['vectors'], z['probe']
        except Exception as e:  # corrupt file: rebuild it
            log.warning(f'경고: 조문 임베딩 캐시를 읽지 못해 다시 임베딩합니다 ({path.name[:12]}…: {type(e).__name__})')
            return None
        if vectors.dtype != np.float32 or len(vectors) != n:
            return None
        return vectors, probe

    def _write(self, path, vectors, probe, meta):
        """Write to a temporary file, then replace, so an interrupted write never leaves a corrupt cache."""
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.folder, suffix='.tmp')
            with os.fdopen(fd, 'wb') as f:
                np.savez(f, vectors=vectors, probe=probe, meta=json.dumps(meta, ensure_ascii=False))
            os.replace(tmp, path)
        except OSError as e:
            log.warning(f'경고: 조문 임베딩 캐시를 쓰지 못했습니다 ({self.folder}: {type(e).__name__})')
