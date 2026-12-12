"""Model folder fingerprint (revision) and server git commit (no model files needed)."""

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from lawbot_model_server import api, revision
from lawbot_model_server.config import ModelEntry
from lawbot_model_server.registry import Registry

from .ms_fakes import AUTH, TOKEN, FakeEmbedder, FakeReranker

BIG = 3 * revision.EDGE  # a size with an unread middle between the first and last 1 MB


def model_dir(tmp_path, name='m'):
    d = tmp_path / name
    d.mkdir()
    (d / 'config.json').write_text('{"a": 1}')
    (d / 'model.safetensors').write_bytes(bytes(BIG))
    return d


# ---- Folder fingerprint ----
def test_same_folder_same_value(tmp_path):
    d = model_dir(tmp_path)
    v = revision.fingerprint(d)
    assert v is not None and v.startswith('sha256:') and len(v) == len('sha256:') + 16
    assert revision.fingerprint(d) == v


def test_copy_has_same_value(tmp_path):
    a, b = model_dir(tmp_path, 'a'), model_dir(tmp_path, 'b')
    assert revision.fingerprint(a) == revision.fingerprint(b)  # paths are relative to the folder


def test_content_change_at_edges_changes_value(tmp_path):
    d = model_dir(tmp_path)
    before = revision.fingerprint(d)
    data = bytearray(BIG)
    data[0] = 1
    (d / 'model.safetensors').write_bytes(bytes(data))
    first = revision.fingerprint(d)
    data[0], data[-1] = 0, 1
    (d / 'model.safetensors').write_bytes(bytes(data))
    assert len({before, first, revision.fingerprint(d)}) == 3


def test_size_and_name_change_value(tmp_path):
    d = model_dir(tmp_path)
    before = revision.fingerprint(d)
    (d / 'config.json').write_text('{"a": 10}')
    sized = revision.fingerprint(d)
    (d / 'config.json').rename(d / 'config2.json')
    assert len({before, sized, revision.fingerprint(d)}) == 3


def test_hidden_files_ignored(tmp_path):
    d = model_dir(tmp_path)
    before = revision.fingerprint(d)
    (d / '.DS_Store').write_bytes(b'x')
    assert revision.fingerprint(d) == before


def test_missing_folder_is_none(tmp_path):
    assert revision.fingerprint(tmp_path / 'none') is None
    assert revision.fingerprint(None) is None  # entry without a path (test stand-in)


# ---- /v1/models·/health ----
def registry_with(path):
    entries = (
        ModelEntry('emb', 'embedding', Path('/models/none-emb')),
        ModelEntry('rr', 'rerank', path),
    )
    reg = Registry(entries, {'embedding': FakeEmbedder, 'rerank': FakeReranker})
    reg.load_fixed()
    return reg


def test_models_listing_has_revision(tmp_path):
    d = model_dir(tmp_path)
    with TestClient(api.create_app(TOKEN, registry_with(d))) as c:
        data = {m['id']: m for m in c.get('/v1/models', headers=AUTH).json()['data']}
    assert data['rr']['revision'] == revision.fingerprint(d)
    assert data['emb']['revision'] is None  # no folder (fake model)


def test_health_has_commit(tmp_path):
    with TestClient(api.create_app(TOKEN, registry_with(tmp_path), commit='abc+dirty')) as c:
        assert c.get('/health', headers=AUTH).json() == {'ready': True, 'commit': 'abc+dirty'}


# ---- git commit ----
def git(cwd, *args):
    subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True)


def test_git_commit_clean_dirty_none(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    git(repo, 'init', '-q')
    (repo / 'f.txt').write_text('1')
    git(repo, 'add', 'f.txt')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'x')
    clean = revision.git_commit(repo)
    assert clean is not None and len(clean) == 40
    (repo / 'f.txt').write_text('2')
    assert revision.git_commit(repo) == clean + '+dirty'
    other = tmp_path / 'plain'
    other.mkdir()
    assert revision.git_commit(other) is None
