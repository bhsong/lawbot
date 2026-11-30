# lawbot/api_client.py  →  모델 서버 클라이언트 (임베딩·리랭크·모델 목록·준비 확인). 생성은 llm.py가 openai SDK로
# 표준 OpenAI 형식 + 확장 필드 (docs/archives/monorepo-openai-api.md): /v1/embeddings의 input_type·max_seq_length, /v1/rerank
# 프록시 환경 변수를 쓰지 않는다 (trust_env=False): 질문이 맥 밖(프록시)으로 나가지 않게 127.0.0.1에 직접 접속
import asyncio
import base64
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any, Literal

import httpx
import numpy as np
from pydantic import ValidationError

from lawbot.consult_trace import TraceClient, capture_call
from lawbot.inference import REQUEST_ID as REQUEST_ID
from lawbot.inference import observe_inference
from lawbot_common import api
from lawbot_common.model_use import mark_use
from lawbot_common.readiness import Readiness, ReadinessError

_INFERENCE_PATHS = {api.EMBEDDINGS_PATH: 'embedding', api.RERANK_PATH: 'rerank'}
CONNECT_TIMEOUT = 5.0


def request_headers():
    rid = REQUEST_ID.get()
    return {'X-Request-Id': rid} if rid else {}


TIMEOUT = httpx.Timeout(
    None, connect=CONNECT_TIMEOUT
)  # 기본: 연결만 5초. 시작할 때 조문 인덱스 인코딩은 오래 걸려 읽기 제한 없음


def request_timeout(read_s):
    """질문 처리 중 호출(질문 임베딩·리랭크·생성)의 시간 상한: 응답 조각 사이가 read_s초를 넘으면 ModelServerTimeout
    (LAWBOT_MODEL_READ_TIMEOUT, service.read_timeout). 연결은 5초"""
    return httpx.Timeout(read_s, connect=CONNECT_TIMEOUT)


class ModelServerError(RuntimeError):
    """모델 서버가 보낸 오류 (status: HTTP 상태, kind: error.type, code: error.code)"""

    def __init__(self, message, status=None, kind=None, code=None):
        super().__init__(message)
        self.status, self.kind, self.code = status, kind, code


class ModelRecoveryError(ModelServerError):
    """A cold-start failure that must end the current question."""


class ModelServerTimeout(TimeoutError):
    """질문 처리 중 모델 서버(또는 외부 생성 API)가 시간 상한 안에 응답하지 않음. 웹앱은 '응답이 없습니다'로 안내"""


_TIMEOUT_REASONS = {
    httpx.ConnectTimeout: 'connect_timeout',
    httpx.ReadTimeout: 'read_timeout',
    httpx.WriteTimeout: 'write_timeout',
    httpx.PoolTimeout: 'pool_timeout',
}


class RouterTimeout(ModelServerTimeout):
    """A timeout with the transport phase when the client can identify it."""

    def __init__(self, cause: BaseException | None):
        super().__init__('계산 라우터가 제한 시간 내에 응답하지 않았습니다.')
        self.reason = _TIMEOUT_REASONS.get(type(cause), 'timeout')


class ModelLoadError(OSError):
    """모델 서버가 답변 모델을 불러오지 못함 (폴더 없음·형식 오류). 웹앱은 '모델 불러오기 실패'로 안내"""


def error_from_body(status, body):
    err = (body or {}).get('error') or {}
    kind, code, msg = err.get('type'), err.get('code'), err.get('message') or f'HTTP {status}'
    if status == 401:
        return ModelServerError(
            '모델 서버 토큰이 맞지 않습니다. 웹앱과 모델 서버의 LAWBOT_MODEL_TOKEN을 같은 값으로 적으세요.',
            401,
            kind,
            code,
        )
    return ModelServerError(f'모델 서버 오류 {code or kind or status}: {msg}', status, kind, code)


MODEL_RECOVERY: ContextVar[Callable[[bool], bool] | None] = ContextVar('model_recovery', default=None)


def _not_ready(error: BaseException) -> bool:
    return (
        isinstance(error, ModelServerError) and error.status == 503 and api.SERVER_NOT_READY in (error.kind, error.code)
    )


def is_unready(error: BaseException | None) -> bool:
    return error is not None and (
        _not_ready(error) or isinstance(error, httpx.ConnectError) or isinstance(error.__cause__, httpx.ConnectError)
    )


def recover_if_unready(error: BaseException | None, *, generation: bool = False) -> bool:
    """Only recover requests that could not connect or that the server rejected before inference."""
    recover = MODEL_RECOVERY.get()
    return recover is not None and is_unready(error) and recover(generation)


class ModelServerClient:
    def __init__(self, url, token, http=None):
        self.url = url.rstrip('/')
        self.token = token
        self.http = http or TraceClient(
            base_url=self.url, headers={'Authorization': f'Bearer {token}'}, timeout=TIMEOUT, trust_env=False
        )
        if http is not None:
            self.http.headers['Authorization'] = f'Bearer {token}'

    def _call(self, method, path, body=None, timeout=None):
        timeout = timeout or TIMEOUT
        stage = _INFERENCE_PATHS.get(path) if method == 'POST' else None
        if stage is not None:
            with observe_inference(stage):
                try:
                    return self._request(method, path, body, timeout)
                except (ConnectionError, ModelServerError) as exc:
                    if not recover_if_unready(exc):
                        raise
                    return self._request(method, path, body, timeout)
        return self._request(method, path, body, timeout)

    def _request(self, method, path, body, timeout):
        mark_use()
        try:
            r = self.http.request(method, path, json=body, timeout=timeout, headers=request_headers())
        except httpx.ConnectTimeout:
            raise ConnectionError('모델 서버에 연결할 수 없습니다 (ConnectTimeout)') from None
        except httpx.TimeoutException:
            read = timeout.read if isinstance(timeout, httpx.Timeout) else timeout
            raise ModelServerTimeout(f'모델 서버가 {read:g}초 동안 응답하지 않았습니다 ({path})') from None
        except httpx.TransportError as e:
            raise ConnectionError(f'모델 서버에 연결할 수 없습니다 ({type(e).__name__})') from e
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = None
            raise error_from_body(r.status_code, body)
        return r.json()

    def _parsed(self, model, method, path, body=None, timeout=None, *, strict=False):
        """_call + 응답 계약 검증 (lawbot_common.api). 형식이 다르면 ModelServerError (서버·웹앱 버전 불일치 등)"""
        data = self._call(method, path, body, timeout)
        try:
            return model.model_validate(data, strict=strict)
        except ValidationError as e:
            loc = '.'.join(map(str, e.errors()[0].get('loc', ())))
            raise ModelServerError(f'모델 서버 응답 형식이 아닙니다 ({path}: {loc or "본문"})') from None

    def ready(self, *, timeout=5):
        return self._parsed(api.HealthResponse, 'GET', api.HEALTH_PATH, timeout=timeout).ready

    def models(self, *, timeout=None):
        """[{id, type, loaded, …}] (/v1/models)"""
        return [m.model_dump() for m in self._parsed(api.ModelsResponse, 'GET', api.MODELS_PATH, timeout=timeout).data]

    async def probe_ready(self, readiness: Readiness):
        await readiness.get(
            f'{self.url}{api.HEALTH_PATH}', self.token, '모델 서버', ready=lambda data: data.get('ready') is True
        )

    async def probe_models(self, readiness: Readiness):
        await self.probe_ready(readiness)
        cards = await readiness.models(f'{self.url}{api.MODELS_PATH}', self.token, '모델 서버')
        try:
            return [api.ModelCard.model_validate(row).model_dump() for row in cards]
        except ValidationError:
            raise ReadinessError('모델 서버', 'InvalidResponse') from None

    def embed(
        self, model, texts, input_type: Literal['query', 'document'] = 'document', max_seq_length=None, timeout=None
    ):
        """(len(texts), dim) float32. base64로 받아 비트 그대로. timeout: 질문이면 request_timeout(…), 없으면 제한 없음"""
        fields: dict[str, Any] = {'model': model, 'input': [str(t) for t in texts], 'encoding_format': 'base64'}
        fields['input_type'] = input_type
        if max_seq_length:
            fields['max_seq_length'] = int(max_seq_length)
        with capture_call(ValueError, ModelServerError, httpx.DecodingError):
            req = api.EmbeddingRequest(**fields)
            res = self._parsed(
                api.EmbeddingResponse, 'POST', api.EMBEDDINGS_PATH, req.model_dump(exclude_unset=True), timeout
            )
            data = _ordered_results(res.data, len(req.input), api.EMBEDDINGS_PATH)
            if not all(isinstance(d.embedding, str) for d in data):
                raise ModelServerError('모델 서버 응답 형식이 아닙니다 (/v1/embeddings: base64가 아님)')
            return np.stack([np.frombuffer(base64.b64decode(str(d.embedding)), dtype='<f4') for d in data]).astype(
                np.float32
            )

    def rerank(self, model, query, documents, instruction=None, timeout=None, *, strict=False):
        """문서 순서대로 점수 목록 (정렬은 호출한 쪽이 한다)"""
        req = api.RerankRequest(
            model=model, query=query, documents=list(documents), **({'instruction': instruction} if instruction else {})
        )
        with capture_call(ValueError, ModelServerError, httpx.DecodingError):
            res = self._parsed(
                api.RerankResponse, 'POST', api.RERANK_PATH, req.model_dump(exclude_unset=True), timeout, strict=strict
            )
            return [item.relevance_score for item in _ordered_results(res.results, len(req.documents), api.RERANK_PATH)]


def _ordered_results[T: (api.EmbeddingItem, api.RerankResult)](items: list[T], count: int, path: str) -> list[T]:
    """Return response items in input order, with exactly one item per input."""
    ordered = sorted(items, key=lambda item: item.index)
    if len(ordered) != count or any(item.index != index for index, item in enumerate(ordered)):
        raise ModelServerError(f'모델 서버 응답 형식이 아닙니다 ({path}: index)')
    return ordered


class Embedder:
    """retriever.Retriever가 쓰는 인코더: 모델 서버의 한 임베딩 모델
    query_timeout: 질문 임베딩(input_type='query')에만 거는 시간 상한. 조문 인덱스(document)는 제한 없음"""

    def __init__(self, client, model, query_timeout=None):
        self.client, self.model, self.query_timeout = client, model, query_timeout

    def encode(self, texts, input_type: Literal['query', 'document'] = 'document', max_seq_length=None):
        timeout = self.query_timeout if input_type == 'query' else None
        return self.client.embed(self.model, texts, input_type, max_seq_length, timeout)


def embedding_revision(models, model):
    return next((row.get('revision') for row in models if row['id'] == model and row.get('type') == 'embedding'), None)


def wait_ready(client, wait_s):
    """Wait for the embedding/rerank server before building an article index."""

    async def probe():
        async with httpx.AsyncClient(trust_env=False) as http:
            await client.probe_ready(Readiness(http, wait_s))

    mark_use()
    asyncio.run(probe())
