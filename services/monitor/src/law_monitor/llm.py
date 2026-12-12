"""Summarize through the dedicated OpenAI-compatible generation endpoint.

Credentials use the same validation as the web app and are sent only in headers.
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

from law_monitor import secrets
from law_monitor.utils.http import HttpClient, HttpError
from lawbot_common.llm_endpoint import endpoint
from lawbot_common.model_use import KEY as MODEL_USE_KEY
from lawbot_common.model_use import keep_models_in_use
from lawbot_common.readiness import ReadinessError, require_generation, server_wait

DEFAULT_MODEL = 'qwen3.8-27b-4bit'


class LLMError(RuntimeError):
    pass


@dataclass(frozen=True)
class LLMConfig:
    url: str
    token: str
    model: str


@dataclass(frozen=True)
class Completion:
    text: str
    usage: dict
    timings: dict
    finish_reason: str | None


def load_config() -> LLMConfig | None:
    values = {key: secrets.get(key, root=True) for key in secrets.ROOT_KEYS}
    if not values['LAWBOT_LLM_BASE_URL']:
        return None
    try:
        url, token, _ = endpoint(values)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    return LLMConfig(url, token, secrets.get('LAW_MONITOR_SUMMARY_MODEL') or DEFAULT_MODEL)


class ChatClient:
    """Chat completion client for the summary step, using the OpenAI-compatible generation server."""

    def __init__(self, config: LLMConfig, http: HttpClient | None = None):
        self.config = config
        # time for the 27B to process a long prompt + time queued behind chatbot requests
        self.http = http or HttpClient(timeout=300, retries=3, min_interval=0, backoff=5)  # 3 attempts = 2 retries

    @property
    def model(self) -> str:
        return self.config.model

    @contextmanager
    def summary_session(self) -> Iterator[None]:
        """Wake local generation and keep it in use until the summary batch ends."""
        if urlsplit(self.config.url).hostname != '127.0.0.1':
            yield
            return
        with keep_models_in_use(secrets.get(MODEL_USE_KEY, root=True, keep_empty=True)):
            wait = server_wait({'LAWBOT_MODEL_SERVER_WAIT': secrets.get('LAWBOT_MODEL_SERVER_WAIT', root=True)})
            try:
                asyncio.run(require_generation(self.config.url, self.config.token, self.model, wait))
            except ReadinessError as exc:
                raise LLMError(str(exc)) from None
            yield

    def complete(self, system: str, user: str, *, max_tokens: int = 800) -> Completion:
        """Return one non-streaming completion (temperature 0, thinking off); raise LLMError on failure."""
        body = {
            'model': self.config.model,
            'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
            'temperature': 0,
            'max_tokens': max_tokens,
            'stream': False,
            'chat_template_kwargs': {'enable_thinking': False},
        }
        try:
            resp = self.http.post(
                f'{self.config.url}/chat/completions',
                json=body,
                headers={'Authorization': f'Bearer {self.config.token}'},
            )
            data = resp.json()
            choice = data['choices'][0]
            text = (choice.get('message') or {}).get('content') or ''
        except HttpError as e:
            raise LLMError(f'모델 서버 요청 실패: {e}') from None
        except ValueError, KeyError, IndexError, TypeError:
            raise LLMError('모델 서버 응답 형식이 아닙니다') from None
        if not text.strip():
            raise LLMError('모델이 빈 요약을 돌려줬습니다')
        return Completion(text.strip(), data.get('usage') or {}, data.get('timings') or {}, choice.get('finish_reason'))
