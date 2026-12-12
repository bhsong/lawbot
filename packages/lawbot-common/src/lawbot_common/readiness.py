"""Cancellable metadata probes; inference never runs in the readiness loop."""

import asyncio
import math
import os
from asyncio import sleep
from collections.abc import Awaitable, Callable
from time import monotonic

import httpx

from lawbot_common.api import SERVER_NOT_READY

MAX_SERVER_WAIT = 60.0
PROBE_TIMEOUT = 5.0
WAIT_INTERVAL = 1.0


def server_wait(env=None) -> float:
    env = os.environ if env is None else env
    raw = env.get('LAWBOT_MODEL_SERVER_WAIT') or str(MAX_SERVER_WAIT)
    try:
        value = float(raw)
    except ValueError:
        raise ValueError('LAWBOT_MODEL_SERVER_WAIT는 초(숫자)여야 합니다.') from None
    if value < 0 or not math.isfinite(value):
        raise ValueError('LAWBOT_MODEL_SERVER_WAIT는 0 이상의 유한한 초여야 합니다.')
    return min(value, MAX_SERVER_WAIT)


class ReadinessError(RuntimeError):
    """Safe to report: never retain an HTTP error body or a transport exception message."""

    def __init__(self, role: str, diagnostic: str, status: int | None = None, *, retryable: bool = False):
        super().__init__(f'{role}: {diagnostic}' + (f' (HTTP {status})' if status is not None else ''))
        self.status = status
        self.retryable = retryable
        self.diagnostic = diagnostic


class ReadinessTimeout(ReadinessError):
    pass


class Readiness:
    """Share one monotonic deadline across all probes, including slow response bodies."""

    def __init__(self, http: httpx.AsyncClient, seconds: float, on_wait: Callable[[], Awaitable[None]] | None = None):
        self.http = http
        self.seconds = seconds
        self.deadline = monotonic() + seconds
        self.on_wait = on_wait

    async def get(self, url: str, token: str, role: str, *, ready: Callable[[dict], bool] | None = None) -> dict:
        """Poll ``url`` until it answers (and ``ready`` accepts the payload) or the deadline passes.

        Retryable failures are retried until the deadline; others raise at once. With ``seconds == 0`` it probes once.
        """
        last = ReadinessError(role, 'ReadinessTimeout')
        while True:
            remaining = self.deadline - monotonic()
            if self.seconds != 0 and remaining <= 0:
                break
            timeout = PROBE_TIMEOUT if self.seconds == 0 else min(PROBE_TIMEOUT, remaining)
            try:
                payload = await self._probe(url, token, role, timeout)
                if self.seconds != 0 and monotonic() >= self.deadline:
                    break
                if ready is None or ready(payload):
                    return payload
                last = ReadinessError(role, 'NotReady')
            except ReadinessError as exc:
                if not exc.retryable:
                    raise
                last = exc
            remaining = self.deadline - monotonic()
            if self.seconds == 0 or remaining <= 0:
                break
            if self.on_wait is not None:
                await self.on_wait()
                remaining = self.deadline - monotonic()
            await sleep(min(WAIT_INTERVAL, max(0, remaining)))
        raise ReadinessTimeout(
            role,
            f'{self.seconds:g}초 안에 준비되지 않았습니다 ({last.diagnostic}). LAWBOT_MODEL_SERVER_WAIT',
            last.status,
        ) from None

    async def _probe(self, url: str, token: str, role: str, timeout: float) -> dict:
        try:
            async with asyncio.timeout(timeout):
                response = await self.http.get(url, headers={'Authorization': f'Bearer {token}'}, timeout=timeout)
        except (TimeoutError, httpx.TransportError) as exc:
            raise ReadinessError(role, type(exc).__name__, retryable=True) from None
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise ReadinessError(role, type(exc).__name__) from None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not response.is_success:
            error = payload.get('error') if isinstance(payload, dict) else None
            retryable = (
                response.status_code == 503
                and isinstance(error, dict)
                and SERVER_NOT_READY in (error.get('type'), error.get('code'))
            )
            raise ReadinessError(role, 'HTTPStatusError', response.status_code, retryable=retryable)
        if not isinstance(payload, dict):
            raise ReadinessError(role, 'InvalidResponse')
        return payload

    async def models(self, url: str, token: str, role: str) -> list[dict]:
        payload = await self.get(url, token, role)
        cards = payload.get('data')
        if not isinstance(cards, list) or not all(
            isinstance(row, dict) and isinstance(row.get('id'), str) for row in cards
        ):
            raise ReadinessError(role, 'InvalidResponse')
        return cards


async def require_generation(url: str, token: str, model: str, seconds: float):
    """Wait for the requested local generation model without sending inference."""
    role = '생성 서버'
    async with httpx.AsyncClient(trust_env=False) as http:
        cards = await Readiness(http, seconds).models(f'{url}/models', token, role)
    if not any(row['id'] == model for row in cards):
        raise ReadinessError(role, 'MissingModel')
