"""Model server: ``uv run lawbot-model-server``.

Listens on 127.0.0.1:<LAWBOT_MODEL_SERVER_PORT> first (/health ready:false) and accepts requests once every
model is loaded. A loading failure exits with status 1 (launchd KeepAlive restarts it after ThrottleInterval).
"""

import threading
import time

import uvicorn

from lawbot_common.logs import logger
from lawbot_model_server import api, config, envfile, revision
from lawbot_model_server.registry import Registry

log = logger('lawbot_model_server', 'model-server')


def build_server(app, port):
    """Bind to 127.0.0.1 only (port 0 picks a free port). api.Guard logs one line per request instead of the uvicorn access log (no question text)."""
    return uvicorn.Server(
        uvicorn.Config(app, host=config.HOST, port=port, log_level='warning', access_log=False, lifespan='on')
    )


def load_models(app, cfg, registry_cls=Registry):
    """Load all embedding/rerank models before publishing readiness."""
    t0 = time.perf_counter()
    reg = registry_cls(cfg.models)
    reg.load_fixed()
    api.set_registry(app, reg)
    log.info(
        f'ready · 불러오기 {time.perf_counter() - t0:.1f}초 · '
        + ', '.join(f'{m["id"]}({m["type"]}, 상주)' for m in reg.listing())
    )


def main():
    envfile.load()
    cfg = config.load()  # refuse to run before loading models when the port, token or model list is missing
    app = api.create_app(
        cfg.token,
        commit=revision.git_commit(envfile.ROOT),
    )
    server = build_server(app, cfg.port)
    failed = []

    def loader():
        try:
            load_models(app, cfg)
        except Exception as e:
            log.warning(f'모델 불러오기 실패: {type(e).__name__}: {e}')
            failed.append(e)
            server.should_exit = True

    threading.Thread(target=loader, daemon=True).start()
    log.info(f'http://{config.HOST}:{cfg.port} 대기 중 (모델 불러오는 동안 /health ready:false)')
    server.run()
    if failed:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
