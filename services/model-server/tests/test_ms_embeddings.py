"""Embedding wrapper tests using a fake SentenceTransformer loader."""

import numpy as np
import pytest

import lawbot_model_server.embeddings as emb_mod


# ---- embedding ----
class FakeST:
    """Stand-in for SentenceTransformer: records encode arguments and the max_seq_length at that time."""

    def __init__(self, path, device=None, model_kwargs=None):
        self.path, self.device, self.kwargs, self.calls = path, device, model_kwargs, []
        self.max_seq_length = 512

    def encode(self, texts, **kw):
        self.calls.append((list(texts), kw, self.max_seq_length))
        return np.arange(len(texts) * 3, dtype=np.float16).reshape(len(texts), 3)


@pytest.fixture
def embedder(ms_env):
    emptied = []
    ms_env.setattr(emb_mod, 'SentenceTransformer', FakeST)
    ms_env.setattr(emb_mod.torch.mps, 'empty_cache', lambda: emptied.append(1))
    e = emb_mod.Embedder('models/emb')
    e.emptied = emptied
    return e


def test_embedding_calls_match_previous_retriever(embedder):
    """Same encode arguments as the chatbot's former Retriever: documents batch 4, questions batch 16 with prompt 'query', normalized."""
    m = embedder.m
    assert m.device == 'mps' and str(m.kwargs['torch_dtype']) == 'torch.float16'
    v = embedder.encode(['조문1', '조문2'], 'document', 2304)
    embedder.encode(['질문'], 'query', 2304)
    assert m.calls[0] == (
        ['조문1', '조문2'],
        {'normalize_embeddings': True, 'batch_size': 4, 'convert_to_numpy': True},
        2304,
    )
    assert m.calls[1] == (
        ['질문'],
        {'normalize_embeddings': True, 'batch_size': 16, 'convert_to_numpy': True, 'prompt_name': 'query'},
        2304,
    )
    assert v.dtype == np.float32 and v.shape == (2, 3)
    assert m.max_seq_length == 512  # original value after the request
    assert len(embedder.emptied) == 1  # release the MPS cache only after document encoding


def test_embedding_default_max_seq_and_bad_type(embedder):
    embedder.encode(['x'])
    assert embedder.m.calls[-1][2] == 512
    with pytest.raises(ValueError, match='input_type'):
        embedder.encode(['x'], 'passage')
