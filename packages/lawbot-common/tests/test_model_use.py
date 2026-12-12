"""Tests for the model use marker that keeps the model servers running."""

import os
import time

import pytest

from lawbot_common import model_use


@pytest.mark.parametrize('configured', [False, True])
def test_mark_use_throttles_for_sixty_seconds(monkeypatch, tmp_path, configured):
    monkeypatch.delenv(model_use.KEY, raising=False)
    marker = tmp_path / 'last-use'
    if configured:
        monkeypatch.setenv('LAWBOT_MODEL_USE_FILE', str(marker))
    clock = [0.0]
    monkeypatch.setattr(model_use, 'monotonic', lambda: clock[0])
    model_use.mark_use()
    if not configured:
        assert not list(tmp_path.iterdir())
        return
    assert marker.read_bytes() == b''
    os.utime(marker, (1, 1))
    clock[0] = 59
    model_use.mark_use()
    assert marker.stat().st_mtime == 1
    clock[0] = 60
    model_use.mark_use()
    assert marker.stat().st_mtime > 1


def test_bad_path_warns_without_raising(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('LAWBOT_MODEL_USE_FILE', str(tmp_path))
    model_use.mark_use()
    assert 'LAWBOT_MODEL_USE_FILE' in capsys.readouterr().out


def test_marker_creates_private_parent_and_file(monkeypatch, tmp_path):
    marker = tmp_path / 'private' / 'last-use'
    monkeypatch.setenv(model_use.KEY, str(marker))
    model_use.mark_use()
    assert marker.parent.stat().st_mode & 0o777 == 0o700
    assert marker.stat().st_mode & 0o777 == 0o600


def test_marker_does_not_follow_symlink(monkeypatch, tmp_path, capsys):
    target = tmp_path / 'unrelated'
    target.write_text('untouched')
    os.utime(target, (1, 1))
    marker = tmp_path / 'last-use'
    marker.symlink_to(target)
    monkeypatch.setenv(model_use.KEY, str(marker))
    model_use.mark_use()
    assert target.stat().st_mtime == 1
    assert model_use.KEY in capsys.readouterr().out


def test_evaluation_refreshes_marker_without_a_model_request(monkeypatch, tmp_path):
    marker = tmp_path / 'last-use'
    monkeypatch.setenv(model_use.KEY, str(marker))
    monkeypatch.setattr(model_use, 'INTERVAL', 0.01)
    with model_use.keep_models_in_use():
        os.utime(marker, (1, 1))
        deadline = time.monotonic() + 2
        while marker.stat().st_mtime == 1:
            assert time.monotonic() < deadline
            time.sleep(0.01)
