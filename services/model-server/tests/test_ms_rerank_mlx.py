"""Reranker wrapper tests using fake loaders and tiny random MLX weights (macOS only)."""

import mlx.core as mx
import mlx.nn as nn
import pytest
from mlx_lm.models import qwen3

import lawbot_model_server.rerank as rr_mod

pytestmark = pytest.mark.mlx

# ---- rerank (small random MLX Qwen3) ----
VOCAB = 64


class FakeTok:
    """One token per character (yes=1, no=2); unlike real BPE, lengths are easy to count."""

    def encode(self, text, add_special_tokens=True):
        assert add_special_tokens is False  # no special tokens, as in the notebook
        return [3 + ord(c) % (VOCAB - 3) for c in text]

    def convert_tokens_to_ids(self, token):
        return {'yes': 1, 'no': 2}.get(token)


def tiny_qwen3(tie=True, seed=0):
    mx.random.seed(seed)
    args = qwen3.ModelArgs(
        model_type='qwen3',
        hidden_size=64,
        num_hidden_layers=2,
        intermediate_size=128,
        num_attention_heads=4,
        rms_norm_eps=1e-6,
        vocab_size=VOCAB,
        num_key_value_heads=2,
        max_position_embeddings=4096,
        head_dim=16,
        tie_word_embeddings=tie,
        rope_theta=10000.0,
    )
    model = qwen3.Model(args)
    mx.eval(model.parameters())
    return model


@pytest.fixture
def make_reranker(ms_env, tmp_path):
    loads = []

    def build(model=None, max_length=rr_mod.MAX_LENGTH, tok=None):
        m = model or tiny_qwen3()

        def load(path):
            loads.append(path)
            return m, tok or FakeTok()

        ms_env.setattr(rr_mod, 'load', load)
        return rr_mod.Reranker(tmp_path, max_length=max_length)

    build.loads = loads
    return build


LAW_TASK = (
    'Given a Korean labor-law question, retrieve the statutory article that directly '
    'provides the legal basis for answering it.'
)


def test_prompt_strings_match_notebook():
    # values copied verbatim from the reranker experiment notebook (changing them breaks comparison with the Colab results)
    assert rr_mod.MAX_LENGTH == 2560
    assert rr_mod.PREFIX == (
        '<|im_start|>system\nJudge whether the Document meets the requirements based on the Query '
        'and the Instruct provided. Note that the answer can only be "yes" or "no".<|im_end|>\n'
        '<|im_start|>user\n'
    )
    assert rr_mod.SUFFIX == '<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n'
    assert rr_mod.pair_text(LAW_TASK, '질문', '문서') == f'Instruct: {LAW_TASK}\nQuery: 질문\nDocument: 문서'


def test_encode_layout_and_truncation(make_reranker):
    r = make_reranker(max_length=400)
    tok = FakeTok()
    pre, suf = tok.encode(rr_mod.PREFIX, add_special_tokens=False), tok.encode(rr_mod.SUFFIX, add_special_tokens=False)
    short = r.encode('q', 'd', LAW_TASK)
    assert short == pre + tok.encode(rr_mod.pair_text(LAW_TASK, 'q', 'd'), add_special_tokens=False) + suf
    # only the middle is truncated from the right; the leading and trailing special strings stay
    long = r.encode('q', '가' * 1000, LAW_TASK)
    assert len(long) == 400 and long[: len(pre)] == pre and long[-len(suf) :] == suf
    assert r.max_mid == 400 - len(pre) - len(suf)


@pytest.mark.parametrize('tie', [True, False])
def test_last_position_logits_match_full_forward(make_reranker, tie):
    # applying lm_head only to the last position must match the last position of the full Model.__call__
    # compared on CPU because this checks the computation structure (some Apple GPUs compute fp32 matmul on a low-precision path with errors around 1e-3)
    model = tiny_qwen3(tie=tie)
    r = make_reranker(model=model)
    ids = r.encode('해고 예고?', '근로기준법 제26조(해고의 예고)\n사용자는 30일 전에 예고', LAW_TASK)
    with mx.stream(mx.cpu):
        full = model(mx.array([ids]))[0, -1]
        got = r._no_yes_logits(ids)
        assert mx.allclose(got, full[mx.array([2, 1])], atol=1e-4).item()


def test_quantized_model_logits(make_reranker):
    # deployment uses 4-bit: the QuantizedEmbedding.as_linear (tied) path must also match the full computation
    model = tiny_qwen3(tie=True)
    nn.quantize(model, group_size=32, bits=4)
    r = make_reranker(model=model)
    ids = r.encode('q', 'doc')
    assert mx.allclose(r._no_yes_logits(ids), model(mx.array([ids]))[0, -1][mx.array([2, 1])], atol=1e-3).item()


def test_yes_probability_is_float32_softmax():
    assert rr_mod.yes_probability(mx.array([0.0, 0.0])) == 0.5
    p = rr_mod.yes_probability(mx.array([1.0, 3.0], dtype=mx.float16))
    assert abs(p - 1 / (1 + 2.718281828**-2)) < 1e-6
    # as in the notebook (float32), large differences saturate at 1.0 -> the chatbot breaks ties by embedding rank
    assert rr_mod.yes_probability(mx.array([-20.0, 20.0])) == rr_mod.yes_probability(mx.array([-30.0, 30.0])) == 1.0


def test_scores_in_unit_interval_and_instruction_used(make_reranker):
    r = make_reranker()
    docs = [f'근로기준법 제{i}조(제목{i})\n본문 {i}' for i in range(1, 5)]
    s = r.score('질문', docs, LAW_TASK)
    assert len(s) == 4 and all(0 <= x <= 1 for x in s)
    assert s == r.score('질문', docs, LAW_TASK)  # same input, same score
    assert s != r.score('질문', docs)  # the instruction is part of the input (a default phrase when absent)
    assert len(make_reranker.loads) == 1  # not reloaded for every scoring call


def test_score_clears_mlx_cache(make_reranker):
    r = make_reranker()
    mx.clear_cache()
    r.score('질문', ['a', 'b' * 128, 'c' * 1024])
    mx.synchronize()
    assert mx.get_cache_memory() == 0


def test_bad_scores_raise_and_clear_mlx_cache(make_reranker):
    r = make_reranker()
    logits = r._no_yes_logits
    r._no_yes_logits = lambda ids: logits(ids) * float('nan')
    mx.clear_cache()
    with pytest.raises(RuntimeError, match='점수가 올바르지 않습니다'):
        r.score('질문', ['a'])
    mx.synchronize()
    assert mx.get_cache_memory() == 0


def test_rerank_load_errors(tmp_path, make_reranker):
    with pytest.raises(FileNotFoundError, match='리랭커 모델 폴더 없음'):
        rr_mod.Reranker(tmp_path / '없음')
    m = tiny_qwen3()
    m.model_type = 'qwen2'
    with pytest.raises(ValueError, match='Qwen3 모델이 아닙니다'):
        make_reranker(model=m)

    class NoYes(FakeTok):
        def convert_tokens_to_ids(self, token):
            return None

    with pytest.raises(ValueError, match='yes/no 토큰'):
        make_reranker(tok=NoYes())
