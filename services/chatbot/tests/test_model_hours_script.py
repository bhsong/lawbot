import os
import plistlib
import subprocess
import sys
import time
from contextlib import suppress
from datetime import datetime
from signal import SIGKILL, SIGTERM

import pytest

from lawbot.paths import ROOT

SCRIPT = ROOT / 'deploy/model-hours/lawbot-model-hours'
MODEL, GENERATION = 'com.lawbot.model-server', 'local.qwen27b'
PROBE = 'uv run --frozen --no-sync python -m lawbot.check_deploy'
ENV_KEY = 'LAWBOT_MODEL_HOURS'


@pytest.fixture
def schedule(tmp_path):
    state = tmp_path / 'state'
    prod = tmp_path / 'fake worktree'
    state.mkdir()
    prod.mkdir()
    (prod / '.env').write_text(f'{ENV_KEY}=06:00-21:30\n', encoding='utf-8')
    calls = tmp_path / 'calls'
    calls.touch()
    launchctl = tmp_path / 'launchctl'
    uv = tmp_path / 'uv'
    date = tmp_path / 'date'
    launchctl.write_text(
        """#!/bin/sh
printf '%s\n' "$*" >> "$CALLS"
case "$1" in
    print)
        case "$2" in
            gui/*/*)
                label=${2##*/}
                [ -f "$STATE/$label" ] && printf 'state = running\n' ;;
            gui/*) if [ -n "${REFRESH_MARKER:-}" ]; then touch -t "$REFRESH_MARKER" "$LAWBOT_MODEL_USE_FILE"; fi; exit 0 ;;
            *) exit 2 ;;
        esac ;;
    bootstrap)
        label=${3##*/}
        : > "$STATE/${label%.plist}" ;;
    bootout)
        label=${2##*/}
        [ -f "$STATE/$label" ] || exit 3
        [ "$FAIL_STOP" != "$label" ] || exit 0
        if [ "$SLOW_STOP" -gt 0 ]; then
            printf '%s\n' "$SLOW_STOP" > "$STATE/stopping-$label"
        else
            mv "$STATE/$label" "$STATE/stopped-$label"
        fi ;;
    *) exit 2 ;;
esac
""",
        encoding='utf-8',
    )
    uv.write_text(
        """#!/bin/sh
printf '%s\n' "uv $*" >> "$CALLS"
[ "$PWD" = "$FAKE_PROD" ] || exit 2
if [ "${6:-}" = lawbot.model_hours ]; then
    shift 4
    if [ -n "$CLOCK" ]; then set -- "$@" --epoch "$CLOCK"; fi
    exec "$TEST_PYTHON" "$@"
fi
[ -z "${LAWBOT_MODEL_USE_FILE:-}" ] || exit 2
case " $* " in *" --wake "*) exit 2 ;; esac
printf 'private deploy check output\n' >&2
case "$UV_EXIT" in
    hang|leave-child)
        if [ "$UV_EXIT" = hang ]; then trap '' TERM; fi
        (trap '' TERM; exec sleep 30) &
        child=$!
        printf '%s %s\\n' "$$" "$child" > "$STATE/probe-pids"
        wait "$child" ;;
    retry|change-window)
        date +%s >> "$STATE/probe-times"
        [ -f "$STATE/probed" ] && exit 0
        : > "$STATE/probed"
        if [ "$UV_EXIT" = change-window ]; then
            printf 'LAWBOT_MODEL_HOURS=08:00-10:00\\n' > .env
        fi
        exit 1 ;;
esac
exit "$UV_EXIT"
""",
        encoding='utf-8',
    )
    date.write_text(
        """#!/bin/sh
case "$1" in
    +%s|'+%s %H:%M:%S')
        if [ -z "$CLOCK" ]; then exec /bin/date "$@"; fi
        epoch=$CLOCK
        if [ -f "$STATE/probed" ] && [ -n "$AFTER_PROBE" ]; then epoch=$AFTER_PROBE; fi
        if [ "$1" = +%s ]; then
            printf '%s\\n' "$epoch"
        else
            wall=$(( epoch % 86400 ))
            printf '%s %02d:%02d:%02d\\n' "$epoch" "$(( wall / 3600 ))" "$(( wall / 60 % 60 ))" "$(( wall % 60 ))"
        fi ;;
    *) exec /bin/date "$@" ;;
esac
""",
        encoding='utf-8',
    )
    for exe in (launchctl, uv, date):
        exe.chmod(0o700)

    def spawn(command, *args, uv_exit=0, fail_stop='', slow_stop=0, clock='', after_probe='', extra_env=None):
        return subprocess.Popen(
            ['/bin/sh', str(SCRIPT), command, '--prod-dir', str(prod), *args],
            env={
                'HOME': str(tmp_path),
                'PATH': f'{tmp_path}:/usr/bin:/bin',
                'CALLS': str(calls),
                'STATE': str(state),
                'FAKE_PROD': str(prod),
                'TEST_PYTHON': sys.executable,
                'UV_EXIT': str(uv_exit),
                'FAIL_STOP': fail_stop,
                'SLOW_STOP': str(slow_stop),
                'CLOCK': str(clock),
                'AFTER_PROBE': str(after_probe),
                **(extra_env or {}),
            },
            cwd=tmp_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )

    yield spawn, state, calls
    if (pids := state / 'probe-pids').is_file():
        for pid in map(int, pids.read_text().split()):
            with suppress(ProcessLookupError):
                os.kill(pid, SIGKILL)


@pytest.fixture
def stop_schedule(schedule, tmp_path):
    sleep = tmp_path / 'sleep'
    sleep.write_text(
        """#!/bin/sh
printf '%s\\n' "sleep $*" >> "$CALLS"
[ "$#" -eq 1 ] && [ "$1" = 1 ] || exit 1
for countdown in "$STATE"/stopping-*; do
    [ -f "$countdown" ] || continue
    read -r remaining < "$countdown" || exit 1
    if [ "$remaining" -eq 1 ]; then
        label=${countdown##*/stopping-}
        mv "$STATE/$label" "$STATE/stopped-$label"
        rm "$countdown"
    else
        printf '%s\\n' "$((remaining - 1))" > "$countdown"
    fi
done
""",
        encoding='utf-8',
    )
    sleep.chmod(0o700)
    return schedule


def run(spawn, *args, **kwargs):
    with spawn(*args, **kwargs) as process:
        try:
            stdout, stderr = process.communicate(timeout=6)
        finally:
            if process.poll() is None:
                process.kill()
        return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)


def assert_result(result, action, message, *, success=True):
    assert result.returncode == (0 if success else 1), (result.stdout, result.stderr)
    assert not (result.stderr if success else result.stdout)
    (line,) = (result.stdout if success else result.stderr).splitlines()
    timestamp, outcome = line.split(' ', 1)
    assert datetime.fromisoformat(timestamp).utcoffset() == datetime.now().astimezone().utcoffset()
    assert timestamp[10] == 'T'
    assert outcome == f'{action}: {message}'


def assert_probe_stopped(pids):
    deadline = time.monotonic() + 1
    for pid in map(int, pids.read_text().split()):
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            assert time.monotonic() < deadline, f'Probe process {pid} is still alive'
            time.sleep(0.02)


def test_apply_at_open_then_at_close(schedule):
    spawn, state, calls = schedule
    prod = state.parent / 'fake worktree'
    (prod / '.env').write_text(
        f'LAWBOT_MODEL_TOKEN=$(touch sourced.env; printf synthetic-secret)\n  export {ENV_KEY} = "07:00-22:30"\n',
        encoding='utf-8',
    )
    (state / MODEL).touch()
    first = run(spawn, 'apply', '--now', '07:00')
    assert_result(first, 'apply', 'Model servers ready.')
    assert not (prod / 'sourced.env').exists() and not (state.parent / 'sourced.env').exists()
    assert 'synthetic-secret' not in first.stdout + first.stderr + calls.read_text()
    domain = f'gui/{os.getuid()}'
    assert [line for line in calls.read_text().splitlines() if line.startswith('bootstrap ')] == [
        f'bootstrap {domain} {state.parent}/Library/LaunchAgents/{GENERATION}.plist'
    ]
    assert PROBE in calls.read_text()
    assert_result(run(spawn, 'apply', '--now', '22:30'), 'apply', 'Model servers unregistered.')
    assert not (state / MODEL).exists() and not (state / GENERATION).exists()
    assert [line for line in calls.read_text().splitlines() if line.startswith('bootout ')] == [
        f'bootout {domain}/{MODEL}',
        f'bootout {domain}/{GENERATION}',
    ]
    assert calls.read_text().count(PROBE) == 1


@pytest.mark.parametrize('label', [MODEL, GENERATION])
def test_apply_at_night_stops_the_only_registered_service(schedule, label):
    spawn, state, calls = schedule
    (state / label).touch()
    assert_result(run(spawn, 'apply', '--now', '03:00'), 'apply', 'Model servers unregistered.')
    assert {path.name for path in state.iterdir()} == {f'stopped-{label}'}
    commands = calls.read_text().splitlines()
    assert [line.rsplit('/', 1)[-1] for line in commands if line.startswith('bootout ')] == [MODEL, GENERATION]
    assert PROBE not in commands


def test_apply_uses_last_model_hours_assignment_with_comment(schedule):
    spawn, state, _ = schedule
    (state.parent / 'fake worktree' / '.env').write_text(
        f'{ENV_KEY}=00:00-23:59\nexport {ENV_KEY}=13:00-22:00 # latest hours\n', encoding='utf-8'
    )
    (state / MODEL).touch()
    assert_result(run(spawn, 'apply', '--now', '12:00'), 'apply', 'Model servers unregistered.')
    assert not (state / MODEL).exists() and not (state / GENERATION).exists()


def test_apply_ignores_inherited_option_variables(schedule):
    spawn, state, calls = schedule
    result = run(spawn, 'apply', '--now', '06:00', uv_exit='retry', extra_env={'hours': '', 'deadline_override': ''})
    assert_result(result, 'apply', 'Model servers ready.')
    assert (state / MODEL).exists() and (state / GENERATION).exists()
    assert calls.read_text().count(PROBE) == 2


def test_apply_explicit_hours_ignore_invalid_file_value(schedule):
    spawn, state, _ = schedule
    (state.parent / 'fake worktree' / '.env').write_text(f'{ENV_KEY}=invalid\n', encoding='utf-8')
    assert_result(run(spawn, 'apply', '--hours', '10:00-14:00', '--now', '10:00'), 'apply', 'Model servers ready.')


@pytest.mark.parametrize('lines', ['LAWBOT_MODEL_HOURS_OTHER=invalid\n', f'{ENV_KEY}=\n'])
def test_apply_without_a_window_starts_models_once(schedule, lines):
    spawn, state, calls = schedule
    (state.parent / 'fake worktree' / '.env').write_text(lines, encoding='utf-8')
    result = run(spawn, 'apply', '--now', '03:00', uv_exit='retry')
    assert_result(result, 'apply', 'Model servers not ready.', success=False)
    assert (state / MODEL).exists() and (state / GENERATION).exists()
    assert calls.read_text().count(PROBE) == 1


@pytest.mark.parametrize('assignment', ['=private-invalid-value', ': 06:00-21:30', ':06:00-21:30'])
def test_apply_invalid_file_value_leaves_both_services_untouched(schedule, assignment):
    spawn, state, calls = schedule
    (state / MODEL).touch()
    (state.parent / 'fake worktree' / '.env').write_text(f'{ENV_KEY}{assignment}\n', encoding='utf-8')
    result = run(spawn, 'apply', '--now', '03:00')
    assert_result(result, 'apply', f'Invalid {ENV_KEY}; use HH:MM-HH:MM.', success=False)
    assert (state / MODEL).exists() and not (state / GENERATION).exists()
    assert not {'bootstrap', 'bootout'} & {line.split()[0] for line in calls.read_text().splitlines()}
    assert PROBE not in calls.read_text()


@pytest.mark.parametrize('now, running', [('06:00', True), ('21:30', False)])
def test_apply_matching_state_has_no_mutations_probes_or_logs(schedule, now, running):
    spawn, state, calls = schedule
    if running:
        (state / MODEL).touch()
        (state / GENERATION).touch()
    result = run(spawn, 'apply', '--now', now)
    assert (result.returncode, result.stdout, result.stderr) == (0, '', '')
    assert (state / MODEL).exists() is running and (state / GENERATION).exists() is running
    assert not {'bootstrap', 'bootout'} & {line.split()[0] for line in calls.read_text().splitlines()}
    assert PROBE not in calls.read_text()


def test_apply_late_start_checks_once_even_before_derived_deadline(schedule):
    spawn, state, calls = schedule
    (state.parent / 'fake worktree' / '.env').write_text(f'{ENV_KEY}=07:00-22:30\n', encoding='utf-8')
    result = run(spawn, 'apply', '--now', '07:10', uv_exit='retry')
    assert_result(result, 'apply', 'Model servers not ready (deadline 07:25).', success=False)
    assert calls.read_text().count(PROBE) == 1


def test_apply_checks_first_calendar_start_until_configured_opening_plus_25_minutes(schedule):
    spawn, state, calls = schedule
    result = run(
        spawn,
        'apply',
        '--hours',
        '06:20-21:30',
        uv_exit='retry',
        clock=23412,
        after_probe=24300,
    )
    assert_result(result, 'apply', 'Model servers not ready (deadline 06:45).', success=False)
    assert (state / MODEL).exists() and (state / GENERATION).exists()
    assert calls.read_text().count(PROBE) == 1


def test_apply_retries_at_first_calendar_start_without_rereading_schedule(schedule):
    spawn, state, calls = schedule
    (state.parent / 'fake worktree' / '.env').write_text(f'{ENV_KEY}=06:20-21:30\n', encoding='utf-8')
    result = run(spawn, 'apply', '--now', '06:30', uv_exit='change-window', clock=23400, after_probe=23700)
    assert_result(result, 'apply', 'Model servers ready.')
    assert (state / MODEL).exists() and (state / GENERATION).exists()
    assert calls.read_text().count(PROBE) == 2
    assert calls.read_text().count('-m lawbot.model_hours') == 1
    assert_result(run(spawn, 'apply', '--now', '07:00'), 'apply', 'Model servers unregistered.')
    assert not (state / MODEL).exists() and not (state / GENERATION).exists()


def test_apply_deadline_override_still_yields_before_next_calendar_tick(schedule):
    spawn, state, calls = schedule
    result = run(
        spawn,
        'apply',
        '--now',
        '06:00',
        '--deadline',
        '07:00',
        uv_exit='retry',
        clock=21600,
        after_probe=23399,
    )
    assert_result(result, 'apply', 'Model servers not ready (deadline 06:29:57).', success=False)
    assert (state / MODEL).exists() and (state / GENERATION).exists()
    assert calls.read_text().count(PROBE) == 1


def test_manual_start_without_deadline_checks_once(schedule):
    spawn, _, calls = schedule
    result = run(spawn, 'start', '--now', '06:01', uv_exit='retry')
    assert_result(result, 'start', 'Model servers not ready.', success=False)
    assert calls.read_text().count(PROBE) == 1


def test_stop_succeeds_if_already_unloaded(stop_schedule):
    spawn, _, calls = stop_schedule
    assert_result(run(spawn, 'stop'), 'stop', 'Model servers unregistered.')
    commands = calls.read_text().splitlines()
    assert [line.rsplit('/', 1)[-1] for line in commands if line.startswith('bootout ')] == [MODEL, GENERATION]
    assert not any(line.startswith(('uv ', 'sleep ')) for line in commands)


@pytest.mark.parametrize(('action', 'slow_stop'), [('stop', 30), ('apply', 2)])
def test_stop_waits_for_unregistration(stop_schedule, action, slow_stop):
    spawn, state, calls = stop_schedule
    (state / MODEL).touch()
    (state / GENERATION).touch()
    assert_result(
        run(spawn, action, slow_stop=slow_stop, clock=22 * 3600),
        action,
        'Model servers unregistered.',
    )
    assert not (state / MODEL).exists() and not (state / GENERATION).exists()
    commands = calls.read_text().splitlines()
    first_bootout = next(index for index, command in enumerate(commands) if command.startswith('bootout '))
    assert commands[first_bootout].endswith(f'/{MODEL}')
    assert commands[first_bootout + 1].startswith('bootout ')
    assert commands[first_bootout + 1].endswith(f'/{GENERATION}')
    assert commands.count('sleep 1') == slow_stop


@pytest.mark.parametrize('value', ['1', '0' * 100 + '1'])
def test_stop_with_one_wait_rechecks_after_sleep(stop_schedule, value):
    spawn, state, calls = stop_schedule
    (state / MODEL).touch()
    assert_result(run(spawn, 'stop', '--stop-wait', value, slow_stop=1), 'stop', 'Model servers unregistered.')
    assert (state / f'stopped-{MODEL}').exists()
    print_model = f'print gui/{os.getuid()}/{MODEL}'
    assert [line for line in calls.read_text().splitlines() if line in (print_model, 'sleep 1')] == [
        print_model,
        'sleep 1',
        print_model,
    ]


def test_stop_shares_one_wait_budget_between_both_services(stop_schedule):
    spawn, state, calls = stop_schedule
    (state / MODEL).touch()
    (state / GENERATION).touch()
    result = run(spawn, 'stop', '--stop-wait', '1', fail_stop=GENERATION, slow_stop=1)
    assert_result(result, 'stop', f'Model server bootout failed: {GENERATION}.', success=False)
    assert not (state / MODEL).exists() and (state / GENERATION).exists()
    assert calls.read_text().splitlines().count('sleep 1') == 1


def test_stop_with_zero_wait_reports_both_labels_without_polling_again(stop_schedule):
    spawn, state, calls = stop_schedule
    (state / MODEL).touch()
    (state / GENERATION).touch()
    result = run(spawn, 'stop', '--stop-wait', '0', slow_stop=1)
    assert_result(result, 'stop', f'Model server bootout failed: {MODEL}, {GENERATION}.', success=False)
    domain = f'gui/{os.getuid()}'
    commands = calls.read_text().splitlines()
    assert [line for line in commands if line.startswith((f'print {domain}/', 'sleep '))] == [
        f'print {domain}/{MODEL}',
        f'print {domain}/{GENERATION}',
    ]


@pytest.mark.parametrize('value', ['', '-1', '1.5', '+1', ' 1', str(2**63), '9' * 100])
def test_stop_rejects_invalid_wait_before_touching_launchd(schedule, value):
    spawn, _, calls = schedule
    result = run(spawn, 'stop', '--stop-wait', value)
    assert result.returncode == 1
    assert 'Usage: lawbot-model-hours ' in result.stderr
    assert not calls.read_text()


def test_start_reports_failure_at_deadline_without_printing_probe_output(schedule):
    spawn, _, calls = schedule
    result = run(spawn, 'start', '--now', '06:01', '--deadline', '06:01', uv_exit=1)
    assert_result(result, 'start', 'Model servers not ready (deadline 06:01).', success=False)
    assert calls.read_text().count(PROBE) == 1


def test_start_caps_a_running_check_at_the_deadline(schedule):
    spawn, state, calls = schedule
    t0 = time.monotonic()
    result = run(spawn, 'start', '--now', '06:24:58', '--deadline', '06:25', uv_exit='hang')
    assert_result(result, 'start', 'Model servers not ready (deadline 06:25).', success=False)
    assert time.monotonic() - t0 < 5
    assert calls.read_text().count(PROBE) == 1
    assert_probe_stopped(state / 'probe-pids')


def test_interrupted_apply_cleans_up_probe_child(schedule):
    spawn, state, _ = schedule
    pids = state / 'probe-pids'
    with spawn('apply', '--now', '06:10', uv_exit='leave-child') as process:
        try:
            deadline = time.monotonic() + 3
            while not pids.is_file() or not pids.read_text().strip():
                assert time.monotonic() < deadline, 'Probe did not start'
                time.sleep(0.02)
            process.send_signal(SIGTERM)
            stdout, stderr = process.communicate(timeout=4)
        finally:
            if process.poll() is None:
                process.kill()
        result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
    assert_result(result, 'apply', 'Model readiness check interrupted.', success=False)
    assert_probe_stopped(pids)


def test_start_retries_a_failed_check_before_an_explicit_deadline(schedule):
    spawn, _, calls = schedule
    result = run(spawn, 'start', '--now', '06:20', '--deadline', '06:25', uv_exit='retry')
    assert_result(result, 'start', 'Model servers ready.')
    assert calls.read_text().count(PROBE) == 2


def test_next_apply_after_midnight_uses_that_days_time_and_stops(schedule):
    spawn, state, calls = schedule
    args = ('--hours', '22:00-00:00')
    assert_result(run(spawn, 'apply', *args, clock=84600), 'apply', 'Model servers ready.')
    assert (state / MODEL).exists() and (state / GENERATION).exists()
    assert_result(run(spawn, 'apply', *args, clock=86400), 'apply', 'Model servers unregistered.')
    assert not (state / MODEL).exists() and not (state / GENERATION).exists()
    assert calls.read_text().count(PROBE) == 1


def test_apply_retries_after_midnight_at_first_calendar_start(schedule):
    spawn, state, _ = schedule
    result = run(
        spawn,
        'apply',
        '--hours',
        '23:50-02:00',
        uv_exit='retry',
        clock=86400,
        after_probe=87299,
    )
    assert_result(result, 'apply', 'Model servers ready.')
    assert (state / 'probe-times').read_text().splitlines() == ['86400', '87299']


def test_apply_does_not_move_an_elapsed_deadline_to_the_next_day(schedule):
    spawn, _, calls = schedule
    result = run(spawn, 'apply', '--hours', '23:50-02:00', '--now', '00:01', '--deadline', '23:55', uv_exit='retry')
    assert_result(result, 'apply', 'Model servers not ready (deadline 23:55).', success=False)
    assert calls.read_text().count(PROBE) == 1


def test_status_only_reports_registration_and_running_state(schedule):
    spawn, state, calls = schedule
    (state / MODEL).touch()
    result = run(spawn, 'status')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f'{MODEL}: registered, running', f'{GENERATION}: not registered']
    assert all(line.startswith('print ') for line in calls.read_text().splitlines())


@pytest.mark.parametrize(
    ('age', 'registered', 'hours', 'changes', 'warning'),
    [
        (3600, False, '', 'start', None),
        (3599, True, '', None, None),
        (3601, True, '', 'stop', None),
        (None, True, '', 'stop', None),
        (None, False, '', None, None),
        (-1, True, '', 'stop', 'future'),
        (-0.5, True, '', 'stop', 'future'),
        ('directory', True, '', 'stop', 'read'),
        ('symlink', True, '', 'stop', 'read'),
        (0, True, '08:00-21:30', 'stop', None),
    ],
)
def test_apply_from_last_use(schedule, age, registered, hours, changes, warning):
    spawn, state, calls = schedule
    clock = 86_400 + 7 * 3600
    use_file = state.parent / 'use folder' / 'last use'
    use_file.parent.mkdir()
    if age == 'directory':
        use_file.mkdir()
    elif age == 'symlink':
        target = use_file.parent / 'target'
        target.touch()
        os.utime(target, (clock, clock))
        use_file.symlink_to(target)
    elif age is not None:
        use_file.touch()
        os.utime(use_file, (clock - age, clock - age))
    (state.parent / 'fake worktree' / '.env').write_text(
        f'{ENV_KEY}={hours}\nLAWBOT_MODEL_USE_FILE="{use_file}"\n', encoding='utf-8'
    )
    if registered:
        for label in (MODEL, GENERATION):
            (state / label).touch()
    result = run(spawn, 'apply', clock=clock)
    assert result.returncode == 0, result.stderr
    commands = calls.read_text().splitlines()
    assert sum(line.startswith('bootstrap ') for line in commands) == (2 if changes == 'start' else 0)
    assert sum(line.startswith('bootout ') for line in commands) == (2 if changes == 'stop' else 0)
    assert commands.count(PROBE) == (1 if changes == 'start' else 0)
    if changes is None:
        assert result.stdout == ''
    if warning is None:
        assert result.stderr == ''
    else:
        assert 'LAWBOT_MODEL_USE_FILE' in result.stderr and warning in result.stderr.lower()


def test_apply_rechecks_marker_immediately_before_bootout(schedule):
    spawn, state, calls = schedule
    clock = int(datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp())
    marker = state.parent / 'last-use'
    marker.touch()
    os.utime(marker, (clock - 3601, clock - 3601))
    for label in (MODEL, GENERATION):
        (state / label).touch()
    result = run(
        spawn,
        'apply',
        '--hours',
        '',
        clock=clock,
        extra_env={
            'LAWBOT_MODEL_USE_FILE': str(marker),
            'REFRESH_MARKER': datetime.fromtimestamp(clock).strftime('%Y%m%d%H%M.%S'),
        },
    )
    assert result.returncode == 0, result.stderr
    assert marker.stat().st_mtime == clock
    assert not any(line.startswith('bootout ') for line in calls.read_text().splitlines())


def test_use_triggered_start_does_not_run_past_sixty_seconds(schedule):
    spawn, state, _ = schedule
    use_file = state.parent / 'last use'
    clock = 86_400 + 7 * 3600
    use_file.touch()
    os.utime(use_file, (clock, clock))
    result = run(
        spawn,
        'apply',
        clock=clock,
        after_probe=clock + 60,
        uv_exit='retry',
        extra_env={'LAWBOT_MODEL_USE_FILE': str(use_file)},
    )
    assert_result(result, 'apply', 'Model servers not ready.', success=False)
    assert (state / 'probe-times').read_text().splitlines() == [str(clock)]


def test_launch_agent_watches_usage_and_keeps_legacy_calendar():
    path = ROOT / 'deploy/launchd/com.lawbot.model-hours.plist.example'
    subprocess.run(['plutil', '-lint', '--', str(path)], check=True, capture_output=True)
    config = plistlib.loads(path.read_bytes())
    assert config['RunAtLoad'] is True and not config.get('KeepAlive')
    assert config['ProgramArguments'] == [f'__PROD_DIR__/{SCRIPT.relative_to(ROOT)}', 'apply']
    assert config['StartCalendarInterval'] == [{'Minute': 0}, {'Minute': 30}]
    assert config['WatchPaths'] == ['__USE_FILE__']
    assert config['StartInterval'] == 300
    assert config['StandardOutPath'] == config['StandardErrorPath'] == '__LOG_DIR__/model-hours.log'
