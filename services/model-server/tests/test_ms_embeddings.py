# Embedding wrapper tests using a fake SentenceTransformer loader.

import numpy as np
import pytest

import lawbot_model_server.embeddings as emb_mod


# ---- embedding ----
class FakeST:
    """SentenceTransformer 대역: encode 호출 인자와 그때의 max_seq_length를 기록"""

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
    """챗봇의 이전 Retriever와 같은 encode 인자: 문서 batch 4, 질문 batch 16 + prompt 'query', 정규화"""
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
    assert m.max_seq_length == 512  # 요청 뒤 원래 값
    assert len(embedder.emptied) == 1  # 문서 인코딩 뒤에만 MPS 캐시 반납


def test_embedding_default_max_seq_and_bad_type(embedder):
    embedder.encode(['x'])
    assert embedder.m.calls[-1][2] == 512
    with pytest.raises(ValueError, match='input_type'):
        embedder.encode(['x'], 'passage')
