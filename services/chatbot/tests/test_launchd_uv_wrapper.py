"""Tests for the launchd templates and the lawbot-uv wrapper script."""

import os
import plistlib
import subprocess

import pytest

from lawbot.paths import ROOT

WRAPPER = ROOT / 'deploy/launchd/lawbot-uv'
UV = '/test/homebrew/bin/uv'
PLACEHOLDERS = {
    '__UV__': UV,
    '__PROD_DIR__': '/test/lawbot prod',
    '__ROOT__': '/test/monitor root',
    '__LOG_DIR__': '/test/logs',
    '__COLLECTOR_DB__': '/test/collector.db',
    '__MONITOR_HOME__': '/test/monitor-data',
    '__CALENDAR_DB__': '/test/calendar.db',
    '__ERP_DATA__': '/test/erp-data',
    '__MATERIALS_DB__': '/test/materials.db',
    '__DAILY_FEED__': '/test/daily.json',
}


@pytest.mark.parametrize(
    ('template', 'expected_wrapper', 'expected_args'),
    [
        (
            'deploy/launchd/com.lawbot.web.plist.example',
            '/test/lawbot prod/deploy/launchd/lawbot-uv',
            ['run', '--frozen', 'lawbot-app'],
        ),
        (
            'deploy/launchd/com.lawbot.model-server.plist.example',
            '/test/lawbot prod/deploy/launchd/lawbot-uv',
            ['run', '--frozen', 'lawbot-model-server'],
        ),
        (
            'services/source-hub/deploy/com.lawbot.monitor.plist.example',
            '/test/monitor root/deploy/launchd/lawbot-uv',
            [
                'run',
                '--project',
                '/test/monitor root/services/source-hub',
                '--frozen',
                '--no-sync',
                'source-hub',
                '--database',
                '/test/collector.db',
                'daily',
                '--root',
                '/test/monitor root',
                '--uv',
                UV,
                '--monitor-home',
                '/test/monitor-data',
                '--calendar-db',
                '/test/calendar.db',
                '--erp-data',
                '/test/erp-data',
                '--materials',
                '/test/materials.db',
                '--out',
                '/test/daily.json',
            ],
        ),
    ],
    ids=['web', 'model-server', 'monitor'],
)
def test_launch_agent_uses_uv_wrapper(template, expected_wrapper, expected_args):
    rendered = (ROOT / template).read_text(encoding='utf-8')
    for placeholder, value in PLACEHOLDERS.items():
        rendered = rendered.replace(placeholder, value)
    config = plistlib.loads(rendered.encode('utf-8'))
    assert config['ProgramArguments'] == [expected_wrapper, *expected_args]
    assert config['EnvironmentVariables']['LAWBOT_UV'] == UV


@pytest.fixture
def fake_uv(tmp_path):
    bin_dir = tmp_path / 'bin with spaces'
    bin_dir.mkdir()
    uv = bin_dir / 'uv'
    uv.write_text(
        """#!/bin/sh
: > uv-called
printf '%s\\n' "$$" "$@"
exit 37
""",
        encoding='utf-8',
    )
    uv.chmod(0o755)
    return uv


def test_wrapper_exec_preserves_arguments_pid_and_exit_code(tmp_path, fake_uv):
    args = ['run', 'path with spaces', '', '--flag=*']
    with subprocess.Popen(
        [WRAPPER, *args],
        cwd=tmp_path,
        env={'PATH': str(tmp_path), 'LAWBOT_UV': str(fake_uv)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=5)
        finally:
            if process.poll() is None:
                process.kill()
    assert process.returncode == 37, stderr
    assert stdout.splitlines() == [str(process.pid), *args]


@pytest.mark.parametrize(
    'uv_path',
    [None, '', 'uv', './uv', 'directory', 'non-executable'],
    ids=['unset', 'empty', 'path-lookup', 'cwd-relative', 'directory', 'non-executable'],
)
def test_wrapper_rejects_invalid_uv_without_running_it(tmp_path, fake_uv, uv_path):
    (tmp_path / 'uv').symlink_to(fake_uv)
    if uv_path == 'directory':
        uv_path = str(fake_uv.parent)
    elif uv_path == 'non-executable':
        fake_uv.chmod(0o644)
        uv_path = str(fake_uv)
    uv_env = {} if uv_path is None else {'LAWBOT_UV': uv_path}
    result = subprocess.run(
        [WRAPPER, 'run'],
        cwd=tmp_path,
        env={'PATH': str(fake_uv.parent), **uv_env},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 1
    assert 'LAWBOT_UV' in result.stderr
    assert not (tmp_path / 'uv-called').exists()


def test_wrapper_is_executable():
    assert os.access(WRAPPER, os.X_OK)
