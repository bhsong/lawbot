"""Security settings only, without models or network (the env fixture and set_auth are in conftest.py)."""

import subprocess
import sys

import pytest

from conftest import set_auth
from lawbot import security


# valid settings
def test_valid_config(env):
    set_auth(env)
    assert security.SERVER_NAME == '127.0.0.1'
    assert security.server_port() == 7860
    assert security.auth() == ('tester', 'test-only-pw')


def test_username_is_stripped(env):
    set_auth(env, user='  tester  ')
    assert security.auth()[0] == 'tester'


# invalid settings
@pytest.mark.parametrize(
    'user,pw,missing',
    [
        (None, 'test-only-pw', ['LAWBOT_USER']),
        ('tester', None, ['LAWBOT_PW']),
        (None, None, ['LAWBOT_USER', 'LAWBOT_PW']),
        ('', 'test-only-pw', ['LAWBOT_USER']),
        ('tester', '', ['LAWBOT_PW']),
        ('   ', 'test-only-pw', ['LAWBOT_USER']),
        ('tester', ' \t\n ', ['LAWBOT_PW']),
    ],
    ids=['no-user', 'no-pw', 'none', 'empty-user', 'empty-pw', 'blank-user', 'blank-pw'],
)
def test_invalid_config_rejected(env, user, pw, missing):
    if user is not None:
        env.setenv('LAWBOT_USER', user)
    if pw is not None:
        env.setenv('LAWBOT_PW', pw)
    with pytest.raises(RuntimeError) as e:
        security.auth()
    for name in missing:
        assert name in str(e.value)


def test_error_does_not_leak_password(env):
    env.setenv('LAWBOT_PW', 'secret-should-not-appear')
    with pytest.raises(RuntimeError) as e:
        security.auth()
    assert 'secret-should-not-appear' not in str(e.value)


# local-only settings (environment variables that change the address are ignored: test_pipeline.test_app_launches_local_only)
def test_no_model_libraries_loaded():
    # the security module must not pull in model or UI libraries
    # another test in the same process may already have imported them, so check in a fresh interpreter
    mods = ('lawbot.web', 'lawbot.retriever', 'lawbot.llm', 'sentence_transformers', 'mlx_lm', 'torch', 'fastapi')
    code = f'import sys, lawbot.security\nprint(",".join(m for m in {mods!r} if m in sys.modules))'
    out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ''


# web app port (LAWBOT_PORT) and instance name (LAWBOT_INSTANCE)
from conftest import free_port


@pytest.mark.parametrize('value', [None, '', '   '], ids=['unset', 'empty', 'blank'])
def test_port_defaults_to_legacy(env, value):
    if value is not None:
        env.setenv('LAWBOT_PORT', value)
    set_auth(env)
    assert security.server_port() == security.SERVER_PORT


def test_port_from_env(env):
    port = free_port()
    set_auth(env)
    env.setenv('LAWBOT_PORT', str(port))
    assert security.server_port() == port


@pytest.mark.parametrize('value', ['1023', '65536', '0', '-1', 'abc', '12.5'])
def test_port_invalid_rejected(env, value):
    set_auth(env)
    env.setenv('LAWBOT_PORT', value)
    with pytest.raises(ValueError, match='LAWBOT_PORT'):
        security.server_port()


def test_port_same_as_model_server_rejected(env):
    port = free_port()
    env.setenv('LAWBOT_PORT', str(port))
    env.setenv('LAWBOT_MODEL_SERVER', f'http://127.0.0.1:{port}')
    with pytest.raises(ValueError, match='LAWBOT_MODEL_SERVER'):
        security.server_port()


def test_instance_name(env):
    assert security.instance_name() is None
    env.setenv('LAWBOT_INSTANCE', '  개발 ')
    assert security.instance_name() == '개발'
    env.setenv('LAWBOT_INSTANCE', '가' * 41)
    with pytest.raises(ValueError, match='LAWBOT_INSTANCE'):
        security.instance_name()
