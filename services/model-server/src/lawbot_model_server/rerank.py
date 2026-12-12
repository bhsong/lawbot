"""P(yes) for each (query, document) pair with Qwen3-Reranker (MLX).

Scoring matches the v4 reranker experiment notebook (lawbot_v4_reranker.ipynb, Colab L4, transformers fp16),
moved here from the chatbot's former reranker.py:
PREFIX + tokenized 'Instruct: …\\nQuery: …\\nDocument: …' truncated from the end to fit MAX_LENGTH + SUFFIX
-> float32 softmax of the no/yes logits at the last position -> P(yes). Batch size 1 as in the notebook (no
padding). The request sets the instruction (the chatbot sends a law-search instruction); without one the
Qwen3-Reranker default is used.
"""

from pathlib import Path
from typing import Any

import mlx.core as mx  # pyright: ignore[reportMissingImports]
from mlx_lm import load  # pyright: ignore[reportMissingImports]

# PREFIX, SUFFIX and MAX_LENGTH are copied verbatim from the reranker experiment notebook (changing them breaks comparison with its results)
MAX_LENGTH = 2560
PREFIX = '<|im_start|>system\nJudge whether the Document meets the requirements based on the Query and the Instruct provided. Note that the answer can only be "yes" or "no".<|im_end|>\n<|im_start|>user\n'
SUFFIX = '<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n'
DEFAULT_INSTRUCTION = (
    'Given a web search query, retrieve relevant passages that answer the query'  # Qwen3-Reranker default
)


def pair_text(instruction, query, doc):
    return f'Instruct: {instruction}\nQuery: {query}\nDocument: {doc}'


def yes_probability(no_yes):
    """float32 softmax([no, yes])[1] as in the notebook. Large differences saturate at 1.0 and can create ties."""
    return float(mx.softmax(no_yes.astype(mx.float32))[1].item())  # pyright: ignore[reportArgumentType] (mlx .item() has a broad declared return type)


class Reranker:
    """Qwen3 reranker on MLX: scores P(yes) for a query and document pair."""

    def __init__(self, path, max_length=MAX_LENGTH):
        path = Path(path)
        if not path.is_dir():  # mlx_lm.load treats a missing path as a Hugging Face repo name and tries to download it
            raise FileNotFoundError(f'리랭커 모델 폴더 없음: {path}')
        self.path, self.max_length = path, max_length
        self.model, self.tok = load(str(path))[:2]  # (model, tokenizer); return_config is not used
        if getattr(self.model, 'model_type', None) != 'qwen3':
            raise ValueError(f'Qwen3 모델이 아닙니다: {path} ({getattr(self.model, "model_type", None)})')
        self.prefix = self.tok.encode(PREFIX, add_special_tokens=False)
        self.suffix = self.tok.encode(SUFFIX, add_special_tokens=False)
        self.max_mid = max_length - len(self.prefix) - len(self.suffix)
        yes, no = self.tok.convert_tokens_to_ids('yes'), self.tok.convert_tokens_to_ids('no')
        if not (isinstance(yes, int) and isinstance(no, int) and yes != no):
            raise ValueError(f'yes/no 토큰을 찾을 수 없습니다: yes={yes!r}, no={no!r}')
        self.no_yes = mx.array([no, yes])

    def encode(self, query, doc, instruction=DEFAULT_INSTRUCTION):
        """Token sequence identical to the notebook's encode_pairs (only the middle part is truncated from the right, cutting the end of the document)."""
        mid = self.tok.encode(pair_text(instruction, query, doc), add_special_tokens=False)
        return self.prefix + mid[: self.max_mid] + self.suffix

    def _no_yes_logits(self, ids):
        """[no, yes] logits at the last position.

        Model.__call__ applies lm_head to every position (2560 × ~150k vocabulary), so the same computation runs
        for the last position only (the same branch as mlx_lm qwen3.Model.__call__).
        """
        m: Any = self.model  # mlx_lm qwen3.Model (attribute types are not declared)
        h = m.model(mx.array([ids]))[:, -1:, :]
        logits = m.model.embed_tokens.as_linear(h) if m.args.tie_word_embeddings else m.lm_head(h)
        return logits[0, -1][self.no_yes]

    def score(self, query, docs, instruction=None):
        """Return P(yes) per document. NaN or infinity makes the ranking unreliable, so they raise."""
        inst = instruction or DEFAULT_INSTRUCTION
        try:
            scores = [yes_probability(self._no_yes_logits(self.encode(query, d, inst))) for d in docs]
            bad = [i for i, s in enumerate(scores) if not 0.0 <= s <= 1.0]
            if bad:
                raise RuntimeError(f'리랭커 점수가 올바르지 않습니다 (문서 {bad}): {[scores[i] for i in bad]}')
            return scores
        finally:
            # Wait for MLX to return in-flight buffers to the cache.
            mx.synchronize()
            mx.clear_cache()
