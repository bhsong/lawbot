"""HTTP contract between the web app and the model server (OpenAI-compatible plus extension fields).

Both sides share this module:
- Request models: the model server validates them (unknown fields are a 400); the web app builds the body.
- Response models: the model server builds them; the web app validates them.
- Error types: values of ``error.type`` that the web app uses to pick its user message and request-log category.

Paths, field names and values follow the OpenAI and Cohere formats as is.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# ---- Paths ----
EMBEDDINGS_PATH, RERANK_PATH = '/v1/embeddings', '/v1/rerank'
MODELS_PATH, HEALTH_PATH = '/v1/models', '/health'

# ---- Error types (error.type) ----
INVALID_REQUEST = 'invalid_request_error'  # 400·404·413
AUTHENTICATION = 'authentication_error'  # 401 token mismatch
SERVER_NOT_READY = 'server_not_ready'  # 503 models still loading at startup
SERVER_ERROR = 'server_error'  # 500 any other model failure (code is the exception name)
MODEL_NOT_FOUND = 'model_not_found'  # code for a 404

# ---- Request limits ----
MAX_INPUTS = 4096  # number of embeddings inputs
MAX_DOCUMENTS = 1000  # number of rerank documents
MAX_SEQ_LIMIT = 32768


# ---- Requests (unknown fields are a 400, never silently ignored) ----
class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class EmbeddingRequest(Strict):
    model: str
    input: str | list[str] = Field(min_length=1, max_length=MAX_INPUTS)
    encoding_format: Literal['float', 'base64'] = 'float'  # base64: raw little-endian float32
    input_type: Literal['query', 'document'] = 'document'  # extension: 'query' applies the query prompt
    max_seq_length: int | None = Field(None, ge=1, le=MAX_SEQ_LIMIT)  # extension
    user: str | None = None


class RerankRequest(Strict):
    model: str
    query: str = Field(min_length=1)
    documents: list[str] = Field(min_length=1, max_length=MAX_DOCUMENTS)
    top_n: int | None = Field(None, ge=1)
    instruction: str | None = None  # extension: task instruction
    return_documents: bool = False


# ---- Responses ----
class Response(BaseModel):
    model_config = ConfigDict(extra='allow')  # receivers accept unknown fields (as with OpenAI responses)


class EmbeddingItem(Response):
    object: Literal['embedding'] = 'embedding'
    index: int
    embedding: str | list[float]  # base64 string or list of floats


class Usage(Response):
    prompt_tokens: int = 0
    total_tokens: int = 0


class EmbeddingResponse(Response):
    object: Literal['list'] = 'list'
    model: str | None = None
    data: list[EmbeddingItem]
    usage: Usage = Usage()


class RerankDocument(Response):
    text: str


class RerankResult(Response):
    index: int
    relevance_score: float
    document: RerankDocument | None = None  # only with return_documents


class RerankResponse(Response):
    id: str | None = None
    model: str | None = None
    results: list[RerankResult]


class ModelCard(Response):
    id: str
    object: Literal['model'] = 'model'
    created: int = 0
    owned_by: str = 'lawbot'
    type: Literal['embedding', 'rerank']
    loaded: bool  # extension: whether the model is loaded now
    # extension: model folder fingerprint 'sha256:<16 chars>' (None without a folder or from an older server)
    revision: str | None = None


class ModelsResponse(Response):
    object: Literal['list'] = 'list'
    data: list[ModelCard]


class HealthResponse(Response):
    ready: bool
    # git commit of the repo that started the model server ('+dirty' if modified, None if unknown)
    commit: str | None = None


class ErrorDetail(Response):
    message: str
    type: str | None = None
    param: str | None = None
    code: str | None = None


class ErrorResponse(Response):
    error: ErrorDetail


def error_body(message, kind, code=None):
    """Error response body from the server (OpenAI format)."""
    return ErrorResponse(error=ErrorDetail(message=message, type=kind, code=code)).model_dump()
