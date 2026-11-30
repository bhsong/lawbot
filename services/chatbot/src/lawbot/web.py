# lawbot/web.py  →  웹앱: uv run lawbot-app [--port N]
# 로그인(메모리 세션 쿠키) · 화면 설정 · 질문 하나를 SSE로 · 답변 피드백 · 빌드한 SPA 파일 (docs/plans/web-spa.md 2절)
# 주소는 127.0.0.1 고정
import argparse
import asyncio
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import CancelledError
from contextlib import nullcontext, suppress
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Annotated

import anyio
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Send

from lawbot import audit_store, consult_store, consult_trace, envfile, feedback, security, settings, view
from lawbot import auth as auth_logic
from lawbot.answer_format import calculator_evidence, concise, review_answer
from lawbot.api_client import MODEL_RECOVERY, ModelRecoveryError, ModelServerError
from lawbot.calc_gate import is_calculation_question
from lawbot.decree import is_decree
from lawbot.hits import Timing
from lawbot.inference import REQUEST_ID, failure_fields
from lawbot.paths import ROOT
from lawbot.service import AskError, ask, load_app, log_request, request_timing
from lawbot_common.edge import via_cloudflare
from lawbot_common.logs import logger
from lawbot_common.model_use import keep_models_in_use, mark_use
from lawbot_common.readiness import ReadinessError

log = logger('lawbot', 'lawbot')

FRONTEND = Path('services/chatbot/frontend')
DIST = ROOT / FRONTEND / 'dist'  # npm run build 결과 (git 제외)
# 화면 소스 지문을 만드는 파일·폴더 (frontend/fingerprint.ts의 SOURCES와 같아야 함)
SOURCES = (
    *(
        FRONTEND / name
        for name in (
            'src',
            'index.html',
            'package.json',
            'package-lock.json',
            'tsconfig.json',
            'vite.config.ts',
            'fingerprint.ts',
        )
    ),
    Path('packages/lawbot-ui/src'),
)
REBUILD = '화면 파일을 다시 만드세요: services/chatbot/frontend에서 npm ci && npm run build'
COOKIE = 'lawbot_session'
SESSION_TTL = 7 * 24 * 3600  # 초. 서버를 다시 띄워도 세션이 사라진다 (메모리)
MAX_SESSIONS = 200
MAX_QUESTION = 2000
EDGE_ATTEMPTS = b'cloudflare:'  # attempt-window key prefix for tunnel requests
LOGIN_FAIL_DELAY = 1.0  # 초. 비밀번호 대입을 느리게
LOGIN_ATTEMPT_CAPACITY = 1024
JSON_BODY_LIMIT = ADMIN_BODY_LIMIT = 64 * 1024
CHAT_BUSY = '앞 질문을 처리 중입니다. 잠시 뒤 다시 질문해 주세요.'
WAITING = '⏳ 앞 질문을 기다리는 중…'
MODEL_PREPARING = '모델 준비 중'
CONFIG_ERROR = '웹앱 설정 오류로 답하지 못했습니다. 서버 로그를 확인하세요.'
TICK = 'tick'  # 화면에 보낼 것이 없는 생성 단계 (보내지 않고 연결 끊김만 확인)
NO_BUILD = '화면 파일이 없습니다. services/chatbot/frontend에서 npm ci && npm run build를 실행하세요. (API는 /api/*)'


class Sessions:
    """Store (user, session ID, creation time, role) under the cookie token."""

    def __init__(self):
        self.items = OrderedDict()
        self.lock = threading.Lock()

    def create(self, user, role: auth_logic.Role = 'user'):
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.items[token] = (user, secrets.token_hex(8), time.monotonic(), role)
            while len(self.items) > MAX_SESSIONS:
                self.items.popitem(last=False)
        return token

    def get(self, token):
        """Return (user, session ID, role) for a live session."""
        with self.lock:
            found = self.items.get(token)
            if found is None:
                return None
            if time.monotonic() - found[2] > SESSION_TTL:
                del self.items[token]
                return None
            return found[0], found[1], found[3]

    def drop(self, token):
        with self.lock:
            self.items.pop(token, None)


def source_fingerprint(root):
    """Hash sorted repository-relative POSIX paths and file bytes, as in fingerprint.ts."""
    root = Path(root)
    files = sorted(
        p.relative_to(root).as_posix()
        for name in SOURCES
        for p in ([root / name] if (root / name).is_file() else (root / name).rglob('*'))
        if p.is_file()
    )
    h = hashlib.sha256()
    for rel in files:
        h.update(rel.encode() + b'\0' + (root / rel).read_bytes() + b'\0')
    return h.hexdigest()


def require_build(dist):
    """빌드한 화면이 지금 소스와 같은지 (운영 반영 때 빌드를 빠뜨리면 옛 화면이 새 API를 부른다). 다르면 RuntimeError"""
    dist = Path(dist)
    if not (dist / 'index.html').is_file():
        raise RuntimeError(f'화면 파일이 없습니다 ({dist}). {REBUILD}')
    try:
        built = json.loads((dist / 'build.json').read_text(encoding='utf-8'))['source']
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f'화면 빌드 정보(build.json)를 읽지 못했습니다. {REBUILD}') from e
    root = dist.parent.resolve().parents[len(FRONTEND.parts) - 1]
    if built != source_fingerprint(root):
        raise RuntimeError(f'화면 파일이 지금 소스와 다릅니다. {REBUILD}')


def sse(event, data):
    """SSE 한 덩어리. JSON은 한 줄 (줄바꿈은 \\n으로 이스케이프됨)"""
    return f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'


def source_item(h):
    return {
        'title': view.source_title(h),
        'scores': view.source_scores(h),
        'body': view.source_body(h),
        'decree': is_decree(h),
    }


def sources_data(hits, cited=None, refused=False):
    return {
        'groups': [
            {'label': label, 'open': opened, 'items': [source_item(h) for h in group]}
            for label, opened, group in view.source_groups(hits, cited, refused)
        ]
    }


def answer_verdict(raw, st: Timing, used, refused, *, calculated):
    """Decide whether to show the generated text using the request's existing checks."""
    if st.get('finish') == 'length':
        return 'truncated'
    if (check := st.get('calculation_metrics', {}).get('calculation_check')) in ('mismatch', 'missing'):
        return f'calculation_{check}'
    if not raw.strip():
        return 'empty'
    if refused:
        return 'refused'
    if calculated:
        # The prompt also includes the calculator's separately verified references.
        return 'shown'
    if not used:
        return 'missing_citation'
    return 'shown'


def answer_display(raw, hits, st: Timing, *, calculated, review=None):
    """Use one completed-answer review for the text, notice and cited cards."""
    if review is None:
        review = review_answer(raw, hits, verified=calculator_evidence(st.get('_calculation', {})))
    used = review.used()
    verdict = answer_verdict(raw, st, used, review.refused, calculated=calculated)
    notice = view.ANSWER_NOTICES.get(verdict)
    text = '' if notice else (view.EMPTY if verdict == 'empty' else review.render())
    return verdict, notice, text, used, review.refused


def chat_events(app, question, remember=None, *, closed_hours: settings.ModelHours | None = None, precheck=None):
    """질문 하나 → (이벤트, 데이터)를 차례로. remember(턴 기록) → turn_id (피드백이 꺼져 있으면 None)
    이벤트: status → sources(모두 펼침) → answer·stats… → sources(인용/검색만 구분) → stats → done, 실패하면 error
    생성 단계에서 화면 글이 그대로면(간결형의 근거·설명 토큰) TICK을 낸다: 받는 쪽이 토큰마다 연결 끊김을 확인하게"""
    outcomes: list[tuple[Timing, str, str | None]] = []
    trace = consult_trace.ACTIVE.get()
    sent_done = False

    def report(st, status, error):
        outcomes.append((st, status, error))

    spec = app.profile.model
    sent_sources, last = False, {}
    calculated = False

    def changed(event, data):
        if last.get(event) == data:
            return []
        last[event] = data
        return [(event, data)]

    pipeline = None
    try:
        if closed_hours is not None:
            started = time.perf_counter()
            request_id = trace.request_id if trace is not None else uuid.uuid4().hex[:12]
            st = request_timing(app, request_id)
            st['total'] = time.perf_counter() - started
            report(st, 'error', 'off_hours')
            raise AskError('off_hours', 'off_hours', None)
        yield 'status', {'text': view.searching_stats(app)}
        if precheck is not None:
            started = time.perf_counter()
            try:
                precheck()
            except ModelRecoveryError as exc:
                request_id = trace.request_id if trace is not None else uuid.uuid4().hex[:12]
                st = request_timing(app, request_id)
                st['total'] = time.perf_counter() - started
                st['failure'] = failure_fields('readiness', exc, request_id)
                report(st, 'error', 'model_server')
                raise AskError('model_server', 'readiness', exc) from exc
        pipeline = ask(
            app,
            question,
            report=report,
            request_id=trace.request_id if trace is not None else None,
            calculation_candidate=is_calculation_question(question),
        )
        for stage, hits, raw, st in pipeline:
            if stage == 'calculation':
                calculation = st['_calculation']
                calculated = calculation['status'] == 'calculated'
                yield 'calculation', calculation
                continue
            if not sent_sources:
                sent_sources = True
                yield 'sources', sources_data(hits)
            if stage != 'done':
                text = '' if calculated else concise(raw, hits, done=False)
                out = (
                    changed('answer', {'text': text, 'draft': True})
                    if text.strip()
                    else changed('status', {'text': view.WRITING})
                )
                out += changed('stats', {'text': view.fmt_stats(spec.label, stage, st)})
                yield from out or [(TICK, None)]
                continue
            with trace.step('display') if trace is not None else nullcontext() as captured:
                verdict, notice, text, used, refused = answer_display(raw, hits, st, calculated=calculated)
                if captured is not None:
                    captured.update(verdict=verdict, text=text, notice=notice, cited=used, refused=refused)
            st['answer_verdict'] = verdict
            yield 'sources', sources_data(hits) if notice else sources_data(hits, used, refused)
            yield from changed('stats', {'text': view.fmt_stats(spec.label, stage, st)})
            tid = None
            if remember is not None and notice is None:
                try:
                    tid = remember(feedback.turn_record(app, question, hits, raw, text, st))
                except Exception as e:  # 피드백 기록 실패는 답변을 막지 않는다
                    log.warning(f'경고: 피드백용 턴 기록 실패 ({type(e).__name__})')
            check = st.get('calculation_metrics', {}).get('calculation_check')
            if check and check != 'not_run':
                yield 'calculation_check', {'status': check}
            final = {'text': text, 'finish': st.get('finish'), 'turn_id': tid}
            if notice:
                final['notice'] = notice
            if trace is not None:
                trace.delivery_status = 'interrupted'
                trace.answer_shown = notice or text
                trace.answer_verdict = verdict
                trace.feedback_turn_id = tid
                if captured is not None:
                    captured['feedback_turn_id'] = tid
            yield 'done', final
            sent_done = True
    except AskError as err:  # 유형(kind)은 요청 로그의 error_type과 같음. 원래 예외는 __cause__
        msg = view.error_message(err.kind, err.__cause__, spec, model_hours=closed_hours)
        if err.kind != 'off_hours':
            if outcomes:
                log.error('질문 처리 실패 %s', outcomes[-1][0].get('failure'))
            else:
                log.error('질문 처리 실패: %s', err.stage)
        message = CONFIG_ERROR if msg is None else msg
        if trace is not None:
            trace.answer_shown = message
            trace.delivery_status = 'interrupted'
            with trace.step('display', error_type=err.kind, notice=message):
                pass
        yield 'error', {'kind': err.kind, 'message': message}
    finally:
        if pipeline is not None and (close := getattr(pipeline, 'close', None)) is not None:
            close()
        if outcomes:
            timing, status, error = outcomes[-1]
            if status == 'ok' and not (sent_done if trace is None else trace.delivery_status == 'sent'):
                status = 'cancelled'
            if trace is None:
                log_request(app, timing, status, error)
            else:
                trace.timing, trace.status, trace.error_type = timing, status, error


def _session(request: Request):
    token = request.cookies.get(COOKIE)
    return request.app.state.sessions.get(token) if token else None


def current(request: Request):
    """Return the current session or raise 401."""
    found = _session(request)
    if found is None:
        raise HTTPException(401, '로그인이 필요합니다.')
    return found


Who = Annotated[tuple, Depends(current)]


class AdminError(HTTPException):
    def __init__(self, status: int, detail: str, code: str):
        super().__init__(status, detail)
        self.code = code


def require_admin(request: Request):
    found = _session(request)
    if found is None:
        raise AdminError(401, '로그인이 필요합니다.', 'login_required')
    if found[2] != 'admin':
        raise AdminError(403, '관리자 권한이 필요합니다.', 'admin_required')
    return found


AdminWho = Annotated[tuple, Depends(require_admin)]


def require_same_origin(request: Request):
    host = request.headers.get('host')
    if not host or request.headers.getlist('origin') != [f'{request.url.scheme}://{host}']:
        raise AdminError(403, '관리자 요청의 출처가 올바르지 않습니다.', 'bad_origin')


async def read_limited_body(request: Request, limit: int, too_large: Exception) -> bytearray:
    """Read a request body without buffering past its byte limit."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise too_large
        body.extend(chunk)
    return body


async def read_admin_body(request: Request) -> bytes:
    too_large = AdminError(413, '관리자 요청 본문이 너무 큽니다.', 'body_too_large')
    return bytes(await read_limited_body(request, ADMIN_BODY_LIMIT, too_large))


async def require_admin_post_rate(request: Request, who: AdminWho):
    limit = request.app.state.admin_post_limit
    sid = who[1]
    if not limit.allowed(sid):
        raise AdminError(429, '관리자 요청이 너무 많습니다.', 'rate_limited')
    limit.record(sid)


def tailnet_only(request: Request):
    """Hide administrator routes from requests that came through the Cloudflare tunnel."""
    if via_cloudflare(request.headers):
        raise HTTPException(404, 'Not Found')


def require_json(request: Request):
    """POST는 JSON만 (SameSite=Strict 쿠키와 함께 다른 사이트의 폼 전송을 막는다)"""
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        raise HTTPException(415, 'JSON으로 보내세요.')


async def read_json(request):
    body = await read_limited_body(request, JSON_BODY_LIMIT, HTTPException(413, '요청 본문이 너무 큽니다.'))
    try:
        return json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise HTTPException(400, 'JSON 형식이 아닙니다.') from e


def valid_chat(body):
    """Read and validate the question from a chat request."""
    if not isinstance(body, dict):
        raise HTTPException(400, '요청 형식이 틀렸습니다.')
    question = body.get('question')
    if not isinstance(question, str) or not question.strip():
        raise HTTPException(400, '질문을 입력해 주세요.')
    if len(question) > MAX_QUESTION:
        raise HTTPException(400, f'질문이 너무 깁니다 (최대 {MAX_QUESTION}자).')
    return question


def config_data(app, fb):
    p = app.profile
    cfg = getattr(app, 'settings', None)
    return {
        'title': view.page_title(app),
        'intro': view.intro_text(app) + view.DISCLAIMER,
        'notice': view.data_notice(app),
        'examples': view.V5_EXAMPLES if p.name == 'v5' else view.EXAMPLES,
        'sources_title': view.sources_title(app),
        'consult_trace': bool(cfg is not None and cfg.consult_trace and cfg.db is not None),
        'feedback': {
            'enabled': fb is not None,
            'reasons': [{'value': v, 'label': k} for k, v in feedback.REASONS.items()] if fb is not None else [],
        },
    }


class ApiCacheControl:
    """Mark API responses as private without buffering streams or static files."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not (scope['path'] == '/api' or scope['path'].startswith('/api/')):
            return await self.app(scope, receive, send)

        async def send_no_store(message):
            if message['type'] == 'http.response.start':
                MutableHeaders(scope=message)['Cache-Control'] = 'no-store'
            await send(message)

        return await self.app(scope, receive, send_no_store)


type _EnvStamp = tuple[int, int, int, int] | None


def _env_stamp(path: Path) -> _EnvStamp:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino, stat.st_size


def _model_hours_reader(path: Path, stamp: _EnvStamp, hours: settings.ModelHours | None):
    last_io_error = None

    def current():
        nonlocal stamp, hours, last_io_error
        try:
            updated = _env_stamp(path)
            if updated != stamp:
                try:
                    hours = settings.parse_model_hours(envfile.read_model_hours(path)) if updated is not None else None
                except ValueError:
                    log.warning('LAWBOT_MODEL_HOURS: .env 값이 잘못되어 직전 운영 시간을 유지합니다.')
                stamp = updated
        except OSError as exc:
            error = type(exc), exc.errno
            if error != last_io_error:
                log.warning('LAWBOT_MODEL_HOURS: .env 파일을 읽을 수 없어 직전 운영 시간을 유지합니다.')
                last_io_error = error
        else:
            last_io_error = None
        return hours

    return current


def create_app(
    app,
    auth: tuple[str, str],
    concurrency: int = 1,
    fb=None,
    dist: Path | None = DIST,
    *,
    admin: auth_logic.AdminCredentials | None = None,
    db: Path | None = None,
    protected=None,
    calendar_url: str | None = None,
    calendar_token: str | None = None,
    model_hours: Callable[[], settings.ModelHours | None] | None = None,
):
    """app: service.load_app() 결과, auth: (사용자, 비밀번호), fb: feedback.Feedback 또는 None, dist: SPA 빌드 폴더"""
    if admin is not None and db is None:
        raise RuntimeError('관리자 계정을 쓰려면 LAWBOT_DB를 설정하세요.')
    cfg = getattr(app, 'settings', None)
    trace_db = cfg.db if cfg is not None and cfg.consult_trace else None
    redactor = (
        partial(consult_store.Redactor, cfg.model_token, cfg.llm_key, cfg.model_server, cfg.llm_url, cfg.port)
        if cfg is not None and trace_db is not None
        else None
    )
    if trace_db is None:
        log.info('상담 기록 저장 꺼짐 (LAWBOT_DB 미설정 또는 LAWBOT_CONSULT_TRACE=0)')
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(ApiCacheControl)
    sessions, slots = Sessions(), asyncio.Semaphore(concurrency)
    chat_requests = 0
    feedback_writes = asyncio.Lock()
    api.state.sessions = sessions
    api.state.admin_post_limit = auth_logic.AttemptWindow(30, 60, MAX_SESSIONS)
    user_b, pw_b = auth[0].encode(), auth[1].encode()
    admin_b = admin.user.encode() if admin is not None else None
    # Edge requests count separately; only the general user is reserved there so the admin name looks unknown.
    reserved = [hashlib.sha256(name).hexdigest() for name in (user_b, admin_b) if name is not None]
    reserved.append(hashlib.sha256(EDGE_ATTEMPTS + user_b).hexdigest())
    failures = auth_logic.AttemptWindow(
        5, 15 * 60, LOGIN_ATTEMPT_CAPACITY, cooldown=True, reserved=reserved, clock=lambda: time.monotonic()
    )
    login_lock, audit_lock = asyncio.Lock(), asyncio.Lock()

    @api.exception_handler(AdminError)
    async def admin_error(_: Request, exc: AdminError):
        return JSONResponse({'detail': exc.detail, 'code': exc.code}, status_code=exc.status_code)

    def matches(user: str, pw: str):
        """둘 다 비교한다 (어느 쪽이 틀렸는지 시간으로 드러나지 않게)"""
        return hmac.compare_digest(user.encode(), user_b) & hmac.compare_digest(pw.encode(), pw_b)

    async def verify_login(user: str, pw: object, role: auth_logic.Role | None, external: bool):
        encoded_user = user.encode()
        # Outside, the admin name is just an unknown name: same dummy-hash work, lockout and no audit.
        is_admin = not external and admin_b is not None and hmac.compare_digest(encoded_user, admin_b)
        key = hashlib.sha256((EDGE_ATTEMPTS if external else b'') + encoded_user).hexdigest()
        role, blocked = await check_attempts(key, is_admin, pw, role)
        if is_admin and admin is not None and db is not None:
            async with audit_lock:
                await anyio.to_thread.run_sync(audit_store.record_login, db, admin.user, role == 'admin')
        return role, blocked

    async def check_attempts(key: str, is_admin: bool, pw: object, role: auth_logic.Role | None):
        async with login_lock:
            blocked = not failures.allowed(key)
            if blocked:
                role = None
            else:
                if admin is not None and isinstance(pw, str):
                    stored = admin.password_hash if is_admin else auth_logic.DUMMY_HASH
                    verified = await anyio.to_thread.run_sync(auth_logic.verify_password, pw, stored)
                    if is_admin and verified:
                        role = 'admin'
                if role is None:
                    failures.record(key)
                else:
                    failures.clear(key)
        return role, blocked

    @api.post('/api/login', dependencies=[Depends(require_json)])
    async def login(request: Request, response: Response):
        body = await read_json(request)
        user, pw = (body.get('user'), body.get('password')) if isinstance(body, dict) else (None, None)
        role: auth_logic.Role | None = (
            'user' if isinstance(user, str) and isinstance(pw, str) and matches(user, pw) else None
        )
        blocked = False
        if isinstance(user, str):
            role, blocked = await verify_login(user, pw, role, via_cloudflare(request.headers))
        if role is None:
            await asyncio.sleep(LOGIN_FAIL_DELAY)
            if blocked:
                raise HTTPException(429, '로그인 시도가 너무 많습니다. 잠시 후 다시 시도하세요.')
            raise HTTPException(401, '사용자명 또는 비밀번호가 틀렸습니다.')
        # https(Tailscale 등 프록시의 X-Forwarded-Proto, uvicorn이 127.0.0.1에서 온 것만 믿음)일 때만 Secure
        secure = request.url.scheme == 'https'
        response.set_cookie(
            COOKIE, sessions.create(user, role), httponly=True, samesite='strict', path='/', secure=secure
        )
        await anyio.to_thread.run_sync(mark_use)
        return {'user': user}

    @api.post('/api/logout', dependencies=[Depends(require_json)])
    def logout(request: Request, response: Response, who: Who):
        sessions.drop(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path='/')
        return {}

    @api.get('/api/me')
    def me(who: Who):
        return {'user': who[0]} if admin is None else {'user': who[0], 'role': who[2]}

    @api.get('/api/config')
    def config(who: Who):
        return config_data(app, fb)

    @api.post('/api/model-use', status_code=204, dependencies=[Depends(require_json)])
    def model_use(who: Who):
        mark_use()
        return Response(status_code=204)

    @api.post('/api/chat', dependencies=[Depends(require_json)])
    async def chat(request: Request, who: Who):
        body = await read_json(request)
        question = valid_chat(body)
        hours = model_hours() if model_hours is not None else getattr(cfg, 'model_hours', None)
        closed_hours = hours if hours is not None and not hours.contains(datetime.now().time()) else None
        needs_slot = closed_hours is None
        remember = partial(fb.remember_turn, who[1]) if fb is not None else None
        trace = None
        if trace_db is not None:
            rid = uuid.uuid4().hex[:12]
            trace = consult_trace.Consultation(
                rid,
                question,
                consult_trace.account_hash(who[0]),
                who[1],
                who[2],
                {'model': app.profile.model.key, 'request_id': rid},
                app.corpus_release_id,
            )
        cookie = request.cookies.get(COOKIE) if trace is not None else None
        return ChatResponse(question, remember, closed_hours, trace, cookie, needs_slot)

    class ChatResponse(StreamingResponse):
        def __init__(self, question, remember, closed_hours, trace, cookie, needs_slot):
            self.send: Send
            self.content = stream(question, remember, closed_hours, trace, needs_slot, self.send_preparing)
            super().__init__(self.content, media_type='text/event-stream')
            self.trace = trace
            self.cookie = cookie
            self.needs_slot = needs_slot

        async def send_preparing(self):
            # The response awaits the worker's next event, so no other body send is in progress.
            await self.send(
                {
                    'type': 'http.response.body',
                    'body': sse('status', {'text': MODEL_PREPARING}).encode(),
                    'more_body': True,
                }
            )

        async def __call__(self, scope, receive, send):
            nonlocal chat_requests
            if self.needs_slot:
                # Allow one waiting request per active slot.
                if chat_requests >= 2 * concurrency:
                    return await JSONResponse({'detail': CHAT_BUSY}, status_code=503)(scope, receive, send)
                chat_requests += 1

            async def send_event(message):
                await send(message)
                if (
                    self.trace is not None
                    and message['type'] == 'http.response.body'
                    and message.get('body', b'').startswith((b'event: done\n', b'event: error\n'))
                ):
                    self.trace.delivery_status = 'sent'

            self.send = send_event if self.trace is not None else send

            try:
                async with anyio.create_task_group() as group:

                    async def cancel_on_disconnect():
                        await self.listen_for_disconnect(receive)
                        group.cancel_scope.cancel()

                    group.start_soon(cancel_on_disconnect)
                    try:
                        await self.stream_response(self.send)
                    finally:
                        group.cancel_scope.cancel()
            finally:
                try:
                    with anyio.CancelScope(shield=True):
                        await self.content.aclose()
                finally:
                    if self.needs_slot:
                        chat_requests -= 1
                    if self.trace is not None:
                        self.trace.end = time.monotonic_ns()
                        with anyio.CancelScope(shield=True):
                            await anyio.to_thread.run_sync(finish_trace, self.trace, self.cookie)

    def finish_trace(trace: consult_trace.Consultation, cookie: str | None):
        assert trace_db is not None and redactor is not None
        try:
            consult_store.save(trace_db, trace, redactor(cookie=cookie))
        except Exception as exc:
            # Storage failures must not surface after the SSE response is sent.
            trace.timing['trace_status'] = 'failed'
            trace.timing['trace_error'] = type(exc).__name__
            log.warning('상담 기록 저장 실패: request_id=%s exception=%s', trace.request_id, type(exc).__name__)
        else:
            trace.timing['trace_status'] = 'saved'
        log_request(app, trace.timing, trace.status, trace.error_type)

    async def stream(question, remember, closed_hours, trace, needs_slot, send_preparing):
        check_models = getattr(app, 'check_models', None)
        waited = False

        async def preparing():
            nonlocal waited
            if not waited:
                waited = True
                await send_preparing()

        async def verify(force):
            assert check_models is not None
            if force:
                await preparing()
            await check_models(force=force, on_wait=preparing)

        def ensure(force=False):
            try:
                anyio.from_thread.run(verify, force)
            except CancelledError:
                raise GeneratorExit from None
            except (ReadinessError, ModelServerError) as exc:
                raise ModelRecoveryError(str(exc), exc.status or 503) from exc
            anyio.from_thread.check_cancelled()

        def recover(generation: bool) -> bool:
            if check_models is None or (generation and app.llm_mode == 'external'):
                return False
            if waited:
                raise ModelRecoveryError('모델 서버가 재기동 후에도 준비되지 않았습니다.', 503)
            ensure(force=True)
            return True

        events = chat_events(
            app, question, remember, closed_hours=closed_hours, precheck=ensure if check_models is not None else None
        )

        def next_event():
            try:
                return next(events, None)
            except GeneratorExit:
                return None

        # Each worker invocation inherits this scope, including after a generator yield.
        with (
            consult_trace.ACTIVE.set(trace),
            REQUEST_ID.set(trace.request_id if trace is not None else None),
            MODEL_RECOVERY.set(recover if check_models is not None else None),
            keep_models_in_use() if needs_slot else nullcontext(),
        ):
            if needs_slot and slots.locked():
                yield sse('status', {'text': WAITING})
            async with slots if needs_slot else nullcontext():
                try:
                    while (item := await anyio.to_thread.run_sync(next_event)) is not None:
                        if item[0] != TICK:
                            yield sse(*item)
                finally:
                    with anyio.CancelScope(shield=True):
                        await anyio.to_thread.run_sync(events.close)

    @api.post('/api/feedback', dependencies=[Depends(require_json)])
    async def feedback_(request: Request, who: Who):
        if fb is None:
            raise HTTPException(404, '피드백이 꺼져 있습니다.')
        body = await read_json(request)
        if not isinstance(body, dict) or not isinstance(body.get('turn_id'), str):
            raise HTTPException(400, '요청 형식이 틀렸습니다.')
        received_at = time.monotonic()
        try:
            # Equal-timestamp records are reviewed in append order.
            async with feedback_writes:
                row = await anyio.to_thread.run_sync(
                    fb.save, who[1], body['turn_id'], body.get('label'), body.get('reason'), received_at
                )
        except ValueError as e:
            raise HTTPException(400, '알 수 없는 피드백입니다.') from e
        except LookupError as e:
            raise HTTPException(404, '기록이 없는 답변입니다.') from e
        except feedback.FeedbackWriteError as e:
            raise HTTPException(503, '피드백을 저장하지 못했습니다. 다시 시도해 주세요.') from e
        return {'saved': row is not None}

    if admin is not None:
        from lawbot.admin import router

        api.include_router(
            router(db, app, protected=protected, calendar_url=calendar_url, calendar_token=calendar_token),
            dependencies=[Depends(tailnet_only)],
        )

        @api.exception_handler(StarletteHTTPException)
        async def admin_route_error(request: Request, exc: StarletteHTTPException):
            if request.url.path.startswith('/api/admin/') and exc.status_code == 405:
                return JSONResponse(
                    {'detail': '허용되지 않는 메서드입니다.', 'code': 'method_not_allowed'},
                    status_code=405,
                    headers=exc.headers,
                )
            return await http_exception_handler(request, exc)

    mount_spa(api, Path(dist) if dist is not None else None)
    return api


def mount_spa(api, dist):
    """빌드한 SPA: /assets/*는 파일, 그 밖의 경로는 dist의 파일 또는 index.html (화면 안 경로). /api/*는 404"""
    root = dist.resolve() if dist is not None and (dist / 'index.html').is_file() else None
    if root is not None:
        api.mount('/assets', StaticFiles(directory=root / 'assets', check_dir=False), name='assets')

    @api.get('/{path:path}', include_in_schema=False)
    def page(path: str):
        if path == 'api' or path.startswith('api/'):
            return JSONResponse({'detail': 'Not Found'}, status_code=404)
        if root is None:
            return HTMLResponse(NO_BUILD, status_code=404)
        file = (root / path).resolve()
        if path and file.is_file() and file.is_relative_to(root):
            return FileResponse(file)
        return FileResponse(root / 'index.html', headers={'Cache-Control': 'no-cache'})


def main(argv=None):
    parser = argparse.ArgumentParser(description='Lawbot 웹앱 (127.0.0.1, 로그인 필수)')
    parser.add_argument('--port', help='포트 (기본: .env의 LAWBOT_PORT). 테스트에서 빈 포트로 띄울 때')
    args = parser.parse_args(argv)
    env_path = None if 'LAWBOT_MODEL_HOURS' in os.environ else envfile.source_path()
    env_stamp = None
    if env_path is not None:
        with suppress(OSError):
            env_stamp = _env_stamp(env_path)
    envfile.load()  # .env (셸에 있는 변수 우선). 설정을 읽기 전에
    cfg = settings.load(web=True)  # 인증·포트·모델·피드백 폴더를 모두 검사 (모델 서버에 접속하기 전에)
    require_build(DIST)  # 화면 파일이 없거나 소스와 다르면 모델 서버에 접속하기 전에 거부
    port = security.server_port(dict(os.environ, LAWBOT_PORT=args.port)) if args.port else cfg.port
    if cfg.auth is None or port is None or cfg.chat_concurrency is None:  # load(web=True)가 채운다
        raise RuntimeError('웹 설정(로그인·포트·동시 처리 수)을 읽지 못했습니다.')
    protected = None
    if cfg.admin is not None:
        from lawbot.admin import load_protected

        protected = load_protected(cfg.db)
    mark_use()
    api = create_app(
        load_app(replace(cfg, port=port)),
        cfg.auth,
        cfg.chat_concurrency,
        cfg.feedback,
        admin=cfg.admin,
        db=cfg.db,
        protected=protected,
        calendar_url=cfg.calendar_api_url,
        calendar_token=cfg.calendar_admin_token,
        model_hours=_model_hours_reader(env_path, env_stamp, cfg.model_hours) if env_path is not None else None,
    )
    log.info(f'웹앱: http://{security.SERVER_NAME}:{port}')
    uvicorn.run(api, host=security.SERVER_NAME, port=port, log_level='warning')


if __name__ == '__main__':
    # Register handlers from the same module that the admin router imports.
    from lawbot.web import main as entry

    entry()
