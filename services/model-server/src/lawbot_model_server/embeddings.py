"""sentence-transformers embeddings (MPS, fp16).

The encode calls match the chatbot's former retriever.Retriever: one list = one encode call (same length
sorting, batching and padding, so fp16 values are identical).
- document: batch 4, no prompt
- query: batch 16, prompt_name='query'
Both are normalized and returned as float32.
"""

from typing import Any

import numpy as np
import torch
from sentence_transformers import SentenceTransformer

BATCH = {'document': 4, 'query': 16}


class Embedder:
    """SentenceTransformer embedding model loaded in fp16 on MPS."""

    def __init__(self, path):
        self.path = path
        self.m = SentenceTransformer(str(path), device='mps', model_kwargs={'torch_dtype': torch.float16})
        self.default_max_seq = self.m.max_seq_length

    def encode(self, texts, input_type='document', max_seq_length=None):
        """Return a ``(len(texts), dim)`` float32 array. ``max_seq_length`` applies to this request only and is restored afterwards."""
        if input_type not in BATCH:
            raise ValueError(f"input_type은 'query' 또는 'document': {input_type!r}")
        self.m.max_seq_length = max_seq_length or self.default_max_seq
        try:
            kw: dict[str, Any] = {'prompt_name': 'query'} if input_type == 'query' else {}
            v = self.m.encode(
                list(texts), normalize_embeddings=True, batch_size=BATCH[input_type], convert_to_numpy=True, **kw
            )
        finally:
            self.m.max_seq_length = self.default_max_seq
        if input_type == 'document':
            torch.mps.empty_cache()  # release temporary memory used for document encoding
        return np.asarray(v, dtype=np.float32)
