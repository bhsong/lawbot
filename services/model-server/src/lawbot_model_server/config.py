"""Model server settings (the LAWBOT_* values in .env that the server reads); imports no model library.

The address is fixed to 127.0.0.1, the port is LAWBOT_MODEL_SERVER_PORT (no default in code) and the token is
LAWBOT_MODEL_TOKEN (at least 16 characters).
Served embedding/rerank models use comma-separated id=path entries relative to the repository root.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from lawbot_common.ports import parse_port
from lawbot_model_server.envfile import ROOT

HOST = '127.0.0.1'  # fixed: not configurable (so questions never leave the machine)
TOKEN_MIN = 16
KINDS = {'embedding': 'LAWBOT_SERVE_EMBEDDING', 'rerank': 'LAWBOT_SERVE_RERANK'}
MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,63}')


@dataclass(frozen=True)
class ModelEntry:
    id: str  # the API's model value
    kind: str  # 'embedding' / 'rerank'
    path: Path  # local model folder (absolute path)


@dataclass(frozen=True)
class Config:
    port: int
    token: str
    models: tuple  # ModelEntry


def port():
    value = (os.environ.get('LAWBOT_MODEL_SERVER_PORT') or '').strip()
    if not value:
        raise RuntimeError('모델 서버 포트가 없어 실행을 거부합니다: .env에 LAWBOT_MODEL_SERVER_PORT를 적으세요.')
    return parse_port('LAWBOT_MODEL_SERVER_PORT', value)


def token():
    """Values are never printed."""
    value = (os.environ.get('LAWBOT_MODEL_TOKEN') or '').strip()
    if len(value) < TOKEN_MIN:
        raise RuntimeError(
            f'LAWBOT_MODEL_TOKEN이 없거나 {TOKEN_MIN}자 미만이라 실행을 거부합니다 (openssl rand -hex 32로 만들어 .env에 적기)'
        )
    return value


def _path(value):
    p = Path(value).expanduser()
    return p if p.is_absolute() else ROOT / p


def parse_models(kind, value):
    """'id=path,id=path' -> list of ModelEntry."""
    name, out = KINDS[kind], []
    for item in (value or '').split(','):
        item = item.strip()
        if not item:
            continue
        mid, sep, path = (x.strip() for x in item.partition('='))
        if not sep or not path or not MODEL_ID.fullmatch(mid):
            raise ValueError(f"{name}는 'id=경로'를 쉼표로 (id는 영문·숫자·._:-): {item!r}")
        out.append(ModelEntry(mid, kind, _path(path)))
    return out


def models():
    out = [e for kind, name in KINDS.items() for e in parse_models(kind, os.environ.get(name))]
    ids = [e.id for e in out]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise ValueError(f'모델 id가 겹칩니다: {dup}')
    if not out:
        raise RuntimeError(f'제공할 모델이 없습니다: .env에 {", ".join(KINDS.values())} 중 하나 이상을 적으세요.')
    return tuple(out)


def load():
    """Check port and token first (refuse to run before loading models)."""
    p, t = port(), token()
    return Config(p, t, models())
