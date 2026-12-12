"""Explicit-only smoke tests: ``uv run pytest -m models services/model-server``.

Covers local embedding/rerank weights and the standalone generation server.
Generation requires LAWBOT_LLM_BASE_URL, LAWBOT_LLM_API_KEY and LAWBOT_PRO_MODEL.
"""

import asyncio
import csv
import os

import pytest

from lawbot_common.llm_endpoint import endpoint
from lawbot_common.model_use import KEY as MODEL_USE_KEY
from lawbot_common.model_use import keep_models_in_use
from lawbot_common.readiness import ReadinessError, require_generation, server_wait
from lawbot_model_server.config import parse_models
from lawbot_model_server.envfile import ROOT

pytestmark = pytest.mark.models


def first(kind, default):
    """Read at module import, before conftest clears the environment variables."""
    env = {'embedding': 'LAWBOT_SERVE_EMBEDDING', 'rerank': 'LAWBOT_SERVE_RERANK'}[kind]
    entries = parse_models(kind, os.environ.get(env))
    return entries[0].path if entries else ROOT / default


GENERATION_ENV = {
    key: os.environ.get(key, '')
    for key in (
        'LAWBOT_LLM_BASE_URL',
        'LAWBOT_LLM_API_KEY',
        'LAWBOT_LLM_ALLOW_EXTERNAL',
        'LAWBOT_PRO_MODEL',
        MODEL_USE_KEY,
        'LAWBOT_MODEL_SERVER_WAIT',
    )
}
EMB = first('embedding', 'models/v4/emb_v4_fp16')
RERANK = first('rerank', 'models/v4/reranker_4b_mlx_4bit')
QUESTION = '해고 예고 없이 갑자기 해고되면 어떻게 하나요?'


def need(path):
    if not path.is_dir():  # requested explicitly with -m models, so fail instead of skipping
        pytest.fail(f'모델 폴더가 없습니다: {path} (docs/operations.md 모델 준비 참고)')


def v4_docs():
    with (ROOT / 'data/v4/articles_v4.csv').open(encoding='utf-8-sig') as f:
        rows = [r for r in csv.DictReader(f) if r['deleted'] == '0']
    return {f'{r["law"]} {r["article_no"]}': f'{r["law"]} {r["article_no"]}({r["title"]})\n{r["text"]}' for r in rows}


@pytest.fixture(scope='module')
def reranker():
    need(RERANK)
    from lawbot_model_server.rerank import Reranker

    return Reranker(RERANK)


LAW_TASK = (
    'Given a Korean labor-law question, retrieve the statutory article that directly '
    'provides the legal basis for answering it.'
)


def test_reranker_tokenizer_matches_notebook_format(reranker):
    from lawbot_model_server.rerank import PREFIX, SUFFIX

    assert reranker.tok.decode(reranker.prefix) == PREFIX and reranker.tok.decode(reranker.suffix) == SUFFIX
    assert reranker.tok.convert_ids_to_tokens(reranker.no_yes.tolist()) == ['no', 'yes']
    ids = reranker.encode('질문', '가나다 ' * 5000, LAW_TASK)
    assert len(ids) == 2560 and ids[-len(reranker.suffix) :] == reranker.suffix


def test_reranker_one_question(reranker):
    docs = v4_docs()
    keys = ['최저임금법 제6조', '남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률 제19조', '근로기준법 제26조']
    s = reranker.score(QUESTION, [docs[k] for k in keys], LAW_TASK)
    assert max(range(3), key=lambda i: s[i]) == 2 and all(0 <= x <= 1 for x in s)
    assert reranker.score(QUESTION, [docs[k] for k in keys], LAW_TASK) == s  # same input, same score


def test_embedding_finds_article():
    need(EMB)
    import numpy as np

    from lawbot_model_server.embeddings import Embedder

    docs = v4_docs()
    keys = ['최저임금법 제6조', '근로기준법 제26조', '근로기준법 제60조']
    e = Embedder(EMB)
    d = e.encode([docs[k] for k in keys], 'document', 2304)
    q = e.encode([QUESTION], 'query', 2304)
    assert d.dtype == np.float32 and np.allclose(np.linalg.norm(d, axis=1), 1, atol=1e-3)
    assert keys[int(np.argmax(d @ q[0]))] == '근로기준법 제26조'


def answer_messages(article, question):
    docs = v4_docs()
    system = (ROOT / 'data/v4/system_v4_concise.txt').read_text(encoding='utf-8').strip()
    user = f'[참고 조문]\n[1] {docs[article]}\n\n[질문]\n{question}'
    return [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]


def test_chat_answers_in_format():
    import httpx
    import openai

    base_url, api_key, external = endpoint(GENERATION_ENV)
    model = GENERATION_ENV['LAWBOT_PRO_MODEL'].strip()
    assert model, 'LAWBOT_PRO_MODEL must name the standalone generation model'
    wait = server_wait(GENERATION_ENV)
    with keep_models_in_use('' if external else GENERATION_ENV.get(MODEL_USE_KEY, '')):
        if not external:
            try:
                asyncio.run(require_generation(base_url, api_key, model, wait))
            except ReadinessError as exc:
                pytest.fail(str(exc), pytrace=False)
        with httpx.Client(trust_env=False, timeout=300) as transport:
            with openai.OpenAI(base_url=base_url, api_key=api_key, http_client=transport, max_retries=0) as client:
                response = client.chat.completions.create(
                    model=model,
                    messages=answer_messages('근로기준법 제26조', QUESTION),
                    max_tokens=256,
                    temperature=0,
                    extra_body={'chat_template_kwargs': {'enable_thinking': False}},
                )
    answer = response.choices[0].message.content or ''
    assert '【결론】' in answer and '제26조' in answer
    assert response.choices[0].finish_reason in ('stop', 'length')
    assert response.usage is not None and response.usage.prompt_tokens > 0
