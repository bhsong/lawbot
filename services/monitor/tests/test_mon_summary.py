"""Summary stage: pending events -> model server (fake) summary -> data/summaries/YYYY-MM-DD.md."""

import hashlib
import json
import os
import sys
from dataclasses import replace
from queue import Queue
from threading import Event

import httpx
import pytest

from law_monitor import checks, cli, secrets, summarize
from law_monitor.app import MissingSecret, RunSummary
from law_monitor.llm import ChatClient, LLMConfig
from law_monitor.utils.http import HttpClient
from lawbot_common import model_use
from mon_helpers import FIXED_NOW, FakeLawGo, SourceRepo, fixture, law_md, make_config, make_monitor
from mon_helpers import isolated_monitor_credentials as isolated_monitor_credentials

RULE = 'kr/소득세법/시행규칙.md'
OLD_MST, NEW_MST = '284987', '286379'
FORMS = [{'law': '소득세법 시행규칙', 'kinds': ['별표', '서식']}]
TOKEN = 'SUMMARY-TEST-TOKEN-ONLY'


@pytest.fixture(autouse=True)
def readiness_without_network(monkeypatch):
    async def request(self, method, url, **kwargs):
        assert method == 'GET' and str(url).endswith('/v1/models')
        return httpx.Response(200, json={'data': [{'id': name} for name in ('qwen3.8-27b-4bit', 'synthetic')]})

    monkeypatch.setattr(httpx.AsyncClient, 'request', request)


class FakeLLM:
    """OpenAI-compatible /v1/chat/completions that echoes the '이름:' lines of the user message back in the summary."""

    def __init__(self, *, fail: int = 0, status: int = 500, finish: str = 'stop'):
        self.fail, self.status, self.finish = fail, status, finish
        self.bodies: list[dict] = []
        self.headers: list[httpx.Headers] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == '/v1/chat/completions'
        body = json.loads(request.content)
        self.bodies.append(body)
        self.headers.append(request.headers)
        if self.fail:
            self.fail -= 1
            return httpx.Response(
                self.status,
                json={'error': {'message': 'busy', 'type': 'server_busy', 'code': 'queue_full'}},
            )
        name = next(line for line in body['messages'][-1]['content'].splitlines() if line.startswith('이름:'))
        content = f'**무엇이 바뀌었나**\n- 가짜 요약 ({name})\n\n**시행일**\n- 원문 확인 필요'
        return httpx.Response(
            200,
            json={
                'id': 'x',
                'object': 'chat.completion',
                'model': body['model'],
                'choices': [
                    {'index': 0, 'message': {'role': 'assistant', 'content': content}, 'finish_reason': self.finish}
                ],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120},
                'timings': {'prompt_tps': 300.0, 'generation_tps': 15.0, 'peak_memory_gb': 19.9},
            },
        )

    def client(self) -> ChatClient:
        http = HttpClient(transport=httpx.MockTransport(self.handler), retries=3, min_interval=0, sleep=lambda s: None)
        return ChatClient(LLMConfig('http://127.0.0.1:9/v1', TOKEN, 'qwen3.8-27b-4bit'), http)


def rule_md(mst: str, promulgated: str, body: str) -> str:
    return law_md(
        '소득세법 시행규칙', {'제100조 (서식)': body}, promulgated=promulgated, effective=promulgated, mst=mst
    )


@pytest.fixture
def legalize(tmp_path):
    repo = SourceRepo(tmp_path / 'src-legalize')
    repo.commit({RULE: rule_md(OLD_MST, '2026-03-20', '서식 v1')}, '재정경제부령: 소득세법 시행규칙 (일부개정)')
    return repo


def monitor_with_events(tmp_path, legalize, llm=None):
    """Monitor that has collected one law event and two appended table/form events (same amendment)."""
    lawgo = FakeLawGo({OLD_MST: fixture('law_284987'), NEW_MST: fixture('law_286379')}).client()
    config = make_config(legalize, laws=[{'name': '소득세법', 'category': 1}], forms=FORMS)
    mon = make_monitor(tmp_path, config, lawgo=lawgo, llm=llm)
    mon.bootstrap(only='legalize_law')
    legalize.commit({RULE: rule_md(NEW_MST, '2026-05-22', '서식 v2')}, '재정경제부령: 소득세법 시행규칙 (일부개정)')
    assert len(mon.collect(only='legalize_law').events) == 3
    return mon


def test_one_call_per_amendment_and_md(tmp_path, legalize):
    llm = FakeLLM()
    mon = monitor_with_events(tmp_path, legalize, llm.client())
    result = mon.summarize(run_line='collectors=1 ok=1 failed=0 events=3')

    assert result.events == 3 and result.calls == 1 and result.failed is None
    assert len(llm.bodies) == 1  # the 2 appended table/form events go with the parent law call
    prompt = llm.bodies[0]['messages'][-1]['content']
    assert '이름: 소득세법 시행규칙' in prompt and '퇴직소득' in prompt  # reasons for enactment and amendment
    assert (
        '서식21 ' in prompt and '서식100의2 ' in prompt
    )  # the source notation (grouped numbers like 0024-02 confuse the model)
    assert '0021-00' not in prompt
    assert '+[별지 제21호서식] <개정 2026. 5. 22.>' in prompt  # form text diff

    assert result.path == mon.paths.home / 'data' / 'summaries' / '2026-11-02.md'
    md = result.path.read_text(encoding='utf-8')
    assert md.startswith('# 법령 변경 요약 2026-11-02')
    assert '자동 요약' in md and 'collectors=1 ok=1 failed=0 events=3' in md
    assert '## 1. 법률·시행령·시행규칙' in md and '### 소득세법 시행규칙' in md
    assert '가짜 요약 (이름: 소득세법 시행규칙' in md
    assert '바뀐 별표·서식 2개' in md and '`서식21`' in md
    assert 'data/events/2026-11-02/' in md  # source event path
    assert all(row is not None for row in mon.state.conn.execute('select processed_at from events').fetchall()[0])

    again = mon.summarize()
    assert again.events == 0 and again.calls == 0
    assert again.path.name == '2026-11-02-063000.md'  # a second run on the same day appends the time
    assert '새 변경 없음' in again.path.read_text(encoding='utf-8')
    assert result.path.read_text(encoding='utf-8') == md  # the earlier file is unchanged


def test_summary_files_at_the_same_time_are_preserved(tmp_path):
    mon = make_monitor(tmp_path, make_config(), collectors=[], llm=FakeLLM().client())
    reports = [mon.summarize(run_line=f'실행 {i}').path for i in range(3)]
    assert len(set(reports)) == 3
    assert all(f'실행 {i}' in path.read_text(encoding='utf-8') for i, path in enumerate(reports))


def test_managed_summary_reuses_model_reply_and_records_all_prompt_events(tmp_path, legalize):
    llm = FakeLLM()
    mon = monitor_with_events(tmp_path, legalize, llm.client())
    sidecar = tmp_path / 'managed.json'
    expected = {
        eid: hashlib.sha256((mon.paths.home / rel).read_bytes()).hexdigest() for eid, rel in mon.state.pending_events()
    }
    result = mon.summarize(managed_summary=(sidecar, 'daily-morning'))
    structured = json.loads(sidecar.read_bytes())
    assert result.calls == len(llm.bodies) == 1
    assert structured['runId'] == 'daily-morning'
    assert len(structured['entries']) == 1
    entry = structured['entries'][0]
    assert {e['eventId']: e['revision'] for e in entry['events']} == expected
    assert entry['text'] in result.path.read_text(encoding='utf-8')
    assert 'data/events/' not in sidecar.read_text()


@pytest.fixture
def forbid_generation(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Disabled model summaries must not load generation settings or construct ChatClient')

    monkeypatch.setattr(cli, 'load_config', forbidden)
    monkeypatch.setattr(cli, 'ChatClient', forbidden)


@pytest.mark.parametrize('managed_writable', [True, False], ids=['writable', 'unwritable'])
def test_managed_daily_with_summary_off(tmp_path, legalize, monkeypatch, capsys, forbid_generation, managed_writable):
    mon = monitor_with_events(tmp_path, legalize)
    mon.config = replace(
        mon.config, checks=(checks.Check('챗봇 조문 데이터', (sys.executable, '-c', 'print("articles updated=no")')),)
    )
    monkeypatch.setattr(cli, 'Monitor', lambda *args, **kwargs: mon)
    secrets.ENV_FILE.write_text('LAW_MONITOR_SUMMARY=off\n', encoding='utf-8')
    plan = tmp_path / 'plan.json'
    plan.write_text(
        json.dumps(
            {
                'run_id': 'daily-summary-off',
                'collectors': ['legalize_law'],
                'law_paths': None,
                'articles_enabled': True,
            }
        ),
        encoding='utf-8',
    )
    assert secrets.get('LAWBOT_LLM_BASE_URL', root=True) is None
    summaries = mon.paths.data / 'summaries'
    managed = summaries / 'managed' / 'daily-summary-off.json'
    managed.parent.mkdir(parents=True)
    stale = {'runId': 'daily-summary-off', 'entries': [{'text': '이전 모델 요약'}]}
    managed.write_text(json.dumps(stale), encoding='utf-8')
    pending = mon.state.pending_events()
    if not managed_writable:
        managed.parent.chmod(0o500)
    try:
        code = cli.main(['--home', str(mon.paths.home), 'daily', '--source-plan', str(plan)])
    finally:
        if not managed_writable:
            managed.parent.chmod(0o700)

    output = capsys.readouterr()
    [run] = mon.state.conn.execute("SELECT status, summary_json FROM runs WHERE mode='summarize'").fetchall()
    summary = json.loads(run['summary_json'])['summarize']
    assert summary['calls'] == 0
    if not managed_writable:
        assert code == 1
        assert '요약 실패' in output.err
        assert run['status'] == 'failed'
        assert summary['pending'] == len(pending)
        assert mon.state.pending_events() == pending
        assert json.loads(managed.read_bytes()) == stale
        return

    assert code == 0
    md = (summaries / '2026-11-02.md').read_text(encoding='utf-8')
    assert '- 실행: 2026-11-02' in md and 'collectors=1 ok=1 failed=0 events=0' in md
    assert '모델 요약을 끔' in md and '자동 요약입니다' not in md
    assert '## 점검' in md and '챗봇 조문 데이터 — 이상 없음: `articles updated=no`' in md
    assert '### 소득세법 시행규칙' in md and '바뀐 별표·서식 2개' in md and '[법제처](' in md
    assert mon.state.pending_events() == []
    assert run['status'] == 'ok'
    assert json.loads(managed.read_bytes()) == {'runId': 'daily-summary-off', 'entries': []}
    [line] = [line for line in output.out.splitlines() if line.startswith('summarize ')]
    assert 'calls=0' in line and 'off' in line.split()


def test_summarize_reenabled_skips_processed_events(tmp_path, legalize, monkeypatch, capsys, forbid_generation):
    mon = monitor_with_events(tmp_path, legalize)
    monkeypatch.setattr(cli, 'Monitor', lambda *args, **kwargs: mon)
    command = ['--home', str(mon.paths.home), 'summarize']
    secrets.ENV_FILE.write_text('LAW_MONITOR_SUMMARY=on\n', encoding='utf-8')
    monkeypatch.setenv('LAW_MONITOR_SUMMARY', 'off')
    assert cli.main(command) == 0
    assert 'calls=0 pending=0 off →' in capsys.readouterr().out
    summaries = mon.paths.data / 'summaries'
    first = (summaries / '2026-11-02.md').read_text(encoding='utf-8')
    assert '모델 요약을 끔' in first and '## 점검\n\n- 이번 실행에서는 점검하지 않음' in first
    assert '### 소득세법 시행규칙' in first and '[법제처](' in first
    assert mon.state.pending_events() == []

    llm = FakeLLM()
    client = llm.client()
    monkeypatch.setattr(cli, 'load_config', lambda: client.config)
    monkeypatch.setattr(cli, 'ChatClient', lambda config: client)
    monkeypatch.delenv('LAW_MONITOR_SUMMARY')
    assert cli.main(command) == 0
    assert not llm.bodies
    assert '새 변경 없음' in (summaries / '2026-11-02-063000.md').read_text(encoding='utf-8')
    assert 'calls=0 pending=0 →' in capsys.readouterr().out
    assert (summaries / '2026-11-02.md').read_text(encoding='utf-8') == first


@pytest.mark.parametrize('mode', ['on', 'off', 'empty', 'down', 'error', 'exception'])
def test_local_summary_keeps_models_in_use_only_for_pending_model_work(tmp_path, legalize, monkeypatch, capsys, mode):
    marker = tmp_path / 'last-use'
    clock = [0.0]
    ticks = Queue()
    waiting, stopped = Event(), Event()

    class Heartbeat:
        def wait(self, timeout):
            waiting.set()
            stop = ticks.get(timeout=5)
            if stop:
                stopped.set()
            return stop

        def set(self):
            ticks.put(True)

    def advance():
        assert waiting.wait(2), 'no heartbeat while local model work is active'
        waiting.clear()
        os.utime(marker, (1, 1))
        clock[0] += model_use.INTERVAL
        ticks.put(False)
        assert waiting.wait(2)
        assert marker.stat().st_mtime > 1

    monkeypatch.setattr(model_use, 'Event', Heartbeat)
    monkeypatch.setattr(model_use, 'monotonic', lambda: clock[0])
    fake = FakeLLM(fail=int(mode == 'error'), status=400)
    handle = fake.handler

    def complete(request):
        for _ in range(3600 // model_use.INTERVAL + 1):
            advance()
        response = handle(request)
        if mode == 'exception':
            raise RuntimeError('unexpected completion failure')
        return response

    monkeypatch.setattr(fake, 'handler', complete)
    client = fake.client()
    mon = (
        make_monitor(tmp_path, make_config(), collectors=[])
        if mode == 'empty'
        else monitor_with_events(tmp_path, legalize)
    )
    monkeypatch.setenv(model_use.KEY, str(marker))
    monkeypatch.setenv('LAWBOT_MODEL_SERVER_WAIT', '0')
    monkeypatch.setenv('LAW_MONITOR_SUMMARY', 'off' if mode == 'off' else 'on')
    monkeypatch.setattr(cli, 'Monitor', lambda *args, **kwargs: mon)
    monkeypatch.setattr(cli, 'load_config', lambda: client.config)
    monkeypatch.setattr(cli, 'ChatClient', lambda config: client)
    probes = []

    async def request(self, method, url, **kwargs):
        assert marker.is_file() and str(url) == f'{client.config.url}/models'
        probes.append(method)
        advance()
        if mode == 'down':
            raise httpx.ConnectError(f'unreachable {client.config.url}')
        return httpx.Response(200, json={'data': [{'id': client.model}]})

    monkeypatch.setattr(httpx.AsyncClient, 'request', request)
    command = ['--home', str(mon.paths.home), 'summarize']
    if mode == 'exception':
        with pytest.raises(RuntimeError, match='unexpected completion failure'):
            cli.main(command)
    else:
        assert cli.main(command) == (1 if mode in ('down', 'error') else 0)
    active = mode not in ('off', 'empty')
    assert probes == (['GET'] if active else [])
    assert marker.exists() is active
    assert stopped.is_set() is active
    assert len(fake.bodies) == (1 if mode in ('on', 'error', 'exception') else 0)
    if mode in ('down', 'error'):
        assert mon.state.pending_count() == 3
    if mode == 'down':
        output = capsys.readouterr()
        assert client.config.url not in output.out + output.err


def test_summary_off_markdown_write_failure_keeps_events_pending(
    tmp_path, legalize, monkeypatch, capsys, forbid_generation
):
    mon = monitor_with_events(tmp_path, legalize)
    pending = mon.state.pending_events()
    monkeypatch.setattr(cli, 'Monitor', lambda *args, **kwargs: mon)
    monkeypatch.setenv('LAW_MONITOR_SUMMARY', 'off')
    summaries = mon.paths.data / 'summaries'
    summaries.mkdir()
    summaries.chmod(0o500)
    try:
        assert cli.main(['--home', str(mon.paths.home), 'summarize']) != 0
    finally:
        summaries.chmod(0o700)
    assert '2026-11-02.md' in capsys.readouterr().err
    assert mon.state.pending_events() == pending


def test_summary_off_events_dir_leaves_matching_db_rows_unchanged(tmp_path, legalize, monkeypatch, forbid_generation):
    llm = FakeLLM()
    mon = monitor_with_events(tmp_path, legalize, llm.client())
    folder = tmp_path / 'replay'
    folder.mkdir()
    for event_id, path in mon.state.pending_events():
        (folder / f'{event_id}.json').write_bytes((mon.paths.home / path).read_bytes())
    before = mon.state.conn.execute('SELECT * FROM events ORDER BY event_id').fetchall()
    assert len(before) == 3 and all(row['processed_at'] is None for row in before)
    monkeypatch.setattr(cli, 'Monitor', lambda *args, **kwargs: mon)
    monkeypatch.setenv('LAW_MONITOR_SUMMARY', 'off')

    assert cli.main(['--home', str(mon.paths.home), 'summarize', '--events-dir', str(folder)]) == 0
    md = (folder / 'summary.md').read_text(encoding='utf-8')
    assert '모델 요약을 끔' in md and '이벤트 3건' in md
    assert mon.state.conn.execute('SELECT * FROM events ORDER BY event_id').fetchall() == before
    assert mon.state.conn.execute("SELECT 1 FROM runs WHERE mode='summarize'").fetchone() is None
    assert not llm.bodies


@pytest.mark.parametrize(('command', 'value'), [('daily', 'disabled'), ('summarize', 'OFF'), ('summarize', '')])
@pytest.mark.parametrize('from_file', [False, True], ids=['environment', 'monitor-file'])
def test_invalid_summary_setting_exits_with_config_error(tmp_path, monkeypatch, capsys, command, value, from_file):
    if from_file:
        secrets.ENV_FILE.write_text(f'LAW_MONITOR_SUMMARY={value}\n', encoding='utf-8')
    else:
        monkeypatch.setenv('LAW_MONITOR_SUMMARY', value)
    mon = make_monitor(tmp_path, make_config(), collectors=[], llm=FakeLLM().client())
    monkeypatch.setattr(cli, 'Monitor', lambda *args, **kwargs: mon)
    monkeypatch.setattr(
        mon, 'collect', lambda **kwargs: RunSummary('fake-run', 'normal', line='fake collection result')
    )
    monkeypatch.setattr(mon, 'check', lambda: [checks.Result('fake check', 0, 'fake check result')])
    assert cli.main(['--home', str(mon.paths.home), command]) == 2
    output = capsys.readouterr()
    assert 'LAW_MONITOR_SUMMARY' in output.err
    if command == 'daily':
        assert output.out.splitlines() == ['fake collection result', 'check fake check — 이상 없음: fake check result']
    assert mon.state.conn.execute("SELECT 1 FROM runs WHERE mode='summarize'").fetchone() is None


@pytest.mark.parametrize('missing_all', [False, True])
def test_missing_event_files_remain_pending_and_can_be_recovered(tmp_path, legalize, missing_all):
    mon = monitor_with_events(tmp_path, legalize, FakeLLM().client())
    items = mon.state.pending_events()
    attachments = [
        item for item in items if json.loads((mon.paths.home / item[1]).read_text())['source'] == 'lawgo_forms'
    ]
    selected = items if missing_all else attachments[:1]
    assert len(selected) == (3 if missing_all else 1)
    renamed = []
    for _, rel in selected:
        path = mon.paths.home / rel
        saved = path.with_suffix('.missing')
        path.rename(saved)
        renamed.append((path, saved))
    result = mon.summarize()
    assert result.failed and result.pending == len(selected) == mon.state.pending_count()
    assert result.calls == (0 if missing_all else 1)
    assert mon.state.last_run()['status'] == 'failed'
    report = result.path.read_text(encoding='utf-8')
    assert '새 변경 없음' not in report and '이벤트 파일' in report
    assert all(event_id in report for event_id, _ in selected)
    for path, saved in renamed:
        saved.rename(path)
    restored = mon.summarize()
    assert restored.failed is None and restored.events == len(selected) and restored.pending == 0
    assert mon.state.pending_count() == 0


def test_header_states_detection_window(tmp_path, legalize):
    """The file date is the run date. Targets are changes newly detected in the repository between the last summary (or bootstrap) and this run."""
    from datetime import datetime

    mon = monitor_with_events(tmp_path, legalize, FakeLLM().client())  # bootstrap and collect both at 11-02 06:30
    first = mon.summarize().path.read_text(encoding='utf-8')
    assert '- 대상: 2026-11-02 06:30 ~ 2026-11-02 06:30 사이 새로 감지된 변경' in first
    assert '공포일과 다를 수 있음' in first

    mon.now = lambda: datetime.fromisoformat('2026-11-03T06:30:00+09:00')
    second = mon.summarize()
    assert second.path.name == '2026-11-03.md'
    assert '- 대상: 2026-11-02 06:30 ~ 2026-11-03 06:30' in second.path.read_text(encoding='utf-8')
    assert mon.state.last_run()['mode'] == 'summarize'


def test_request_shape_and_token_not_saved(tmp_path, legalize):
    llm = FakeLLM()
    mon = monitor_with_events(tmp_path, legalize, llm.client())
    result = mon.summarize()
    body = llm.bodies[0]
    assert (
        body['model'] == 'qwen3.8-27b-4bit' and body['temperature'] == 0 and body['max_tokens'] == 1200
    )  # group with appended tables/forms
    assert body['chat_template_kwargs'] == {'enable_thinking': False} and body['stream'] is False
    assert body['messages'][0]['role'] == 'system' and '지어내지' in body['messages'][0]['content']
    assert llm.headers[0]['authorization'] == f'Bearer {TOKEN}'
    for path in [result.path, *mon.paths.logs.glob('*.log')]:
        assert TOKEN not in path.read_text(encoding='utf-8')
    assert '19.9' in next(mon.paths.logs.glob('*.log')).read_text(encoding='utf-8')  # MLX peak in the log


def test_truncated_summary_is_marked(tmp_path, legalize):
    mon = monitor_with_events(tmp_path, legalize, FakeLLM(finish='length').client())
    md = mon.summarize().path.read_text(encoding='utf-8')
    assert '길이 제한으로 잘림' in md


def test_lone_law_uses_smaller_limit():
    assert summarize.max_tokens_for(summarize.Group({'event_id': 'p'}, [])) == 800
    assert summarize.max_tokens_for(summarize.Group({'event_id': 'p'}, [{'event_id': 'c'}])) == 1200


def test_label_from_item_id():
    assert summarize.label({'target': {'item_id': '서식 0024-02'}}) == '서식24의2'
    assert summarize.label({'target': {'item_id': '별지 0002-00'}}) == '별지2'
    assert summarize.label({'target': {'item_id': '이상한 값'}}) == '이상한 값'
    assert summarize._title({'target': {'item_name': '삭제 &lt;2026. 3. 20.&gt;'}}) == '삭제 <2026. 3. 20.>'


def test_failure_keeps_events_pending(tmp_path, legalize):
    down = FakeLLM(fail=10**6)
    mon = monitor_with_events(tmp_path, legalize, down.client())
    result = mon.summarize()
    assert result.failed and result.calls == 0
    md = result.path.read_text(encoding='utf-8')
    assert '요약 실패' in md and '대기 이벤트 3건' in md and TOKEN not in md
    assert mon.state.pending_count() == 3
    assert len(down.bodies) == 3  # stops after 3 attempts (2 retries); the next group is not called

    mon.llm = FakeLLM().client()
    later = mon.summarize()
    assert later.events == 3 and later.calls == 1 and mon.state.pending_count() == 0


@pytest.mark.parametrize('fail', [3, 1])
def test_busy_summary_retries_before_failing_or_succeeding(tmp_path, legalize, monkeypatch, fail):
    busy = FakeLLM(fail=fail, status=503)
    waits = []
    monkeypatch.setattr(
        'law_monitor.llm.HttpClient',
        lambda **kw: HttpClient(transport=httpx.MockTransport(busy.handler), sleep=waits.append, **kw),
    )
    client = ChatClient(LLMConfig('http://127.0.0.1:9/v1', TOKEN, 'synthetic'))
    mon = monitor_with_events(tmp_path, legalize, client)
    result = mon.summarize()
    md = result.path.read_text(encoding='utf-8')
    if fail == 3:
        assert result.failed and 'HTTP 503' in result.failed
        assert result.calls == 0
        assert mon.state.pending_count() == 3
        assert '요약 실패' in md and '대기 이벤트 3건' in md
        assert len(busy.bodies) == 3
        assert waits == [5, 10]
    else:
        assert not result.failed
        assert result.events == 3 and result.calls == 1
        assert mon.state.pending_count() == 0
        assert '가짜 요약' in md and '요약 실패' not in md
        assert len(busy.bodies) == 2
        assert waits == [5]


def test_collector_failing_is_warning_without_model(tmp_path):
    from test_mon_runner import BrokenCollector

    llm = FakeLLM()
    mon = make_monitor(tmp_path, make_config(), collectors=[BrokenCollector()], llm=llm.client())
    for _ in range(3):
        mon.collect()
    result = mon.summarize()
    assert result.calls == 0 and llm.bodies == []
    md = result.path.read_text(encoding='utf-8')
    assert '## 경고' in md and 'broken_source' in md and '3회 연속' in md
    assert mon.state.pending_count() == 0


def test_replay_folder_summary_does_not_touch_state(tmp_path, legalize):
    llm = FakeLLM()
    lawgo = FakeLawGo({OLD_MST: fixture('law_284987'), NEW_MST: fixture('law_286379')}).client()
    config = make_config(legalize, laws=[{'name': '소득세법', 'category': 1}], forms=FORMS)
    mon = make_monitor(tmp_path, config, lawgo=lawgo, llm=llm.client())
    first = legalize.head()
    second = legalize.commit({RULE: rule_md(NEW_MST, '2026-05-22', '서식 v2')}, '개정')
    mon.replay('legalize-kr', first, second)
    folder = mon.paths.replay / f'{first[:8]}_{second[:8]}'
    result = mon.summarize(events_dir=folder)
    assert result.path == folder / 'summary.md' and result.calls == 1 and result.events == 3
    assert f'- 대상: replay 구간 `{folder.name}`' in result.path.read_text(encoding='utf-8')
    assert mon.state.pending_count() == 0 and mon.state.conn.execute('select count(*) from events').fetchone()[0] == 0


# ---- Prompt length ----


def _event(tmp_path, eid, *, source='legalize_law', parent=None, diff='', title='서식', chunk=''):
    path = tmp_path / f'{eid}.diff'
    path.write_text(diff, encoding='utf-8')
    return {
        'event_id': eid,
        'source': source,
        'category': 1,
        'change_type': 'attachment_changed' if parent else 'law_amended',
        'target': {'law_name': '조세특례제한법 시행규칙', 'item_id': f'서식 {eid}', 'item_name': title},
        'dates': {'promulgation': '2026-03-20', 'effective': '2026-03-20'},
        'diff': {
            'path': path.name,
            'chunks': [{'article': '제1조', 'kind': 'changed', 'diff': chunk}] if chunk else [],
        },
        'context': {'parent_event_id': parent, 'amendment_reason': '이유', 'lawgo': {}},
    }


@pytest.mark.parametrize('use_model', [False, True], ids=['off', 'on'])
def test_summary_form_list_limit_only_applies_with_model(tmp_path, use_model):
    mon = make_monitor(tmp_path, make_config(), collectors=[], llm=FakeLLM().client())
    folder = mon.paths.home / 'replay'
    folder.mkdir()
    parent = _event(mon.paths.home, 'p')
    kids = [
        _event(
            mon.paths.home,
            f'form-{i:02}',
            source='lawgo_forms',
            parent='p',
            title=f'{i:02}번 서식 고유 제목' + (' 상세 명칭' * 12 if i == 16 else ''),
        )
        for i in range(1, 17)
    ]
    for event in [parent, *kids]:
        eid = event['event_id']
        if eid != 'form-01':
            event['context']['source_url'] = f'https://www.law.go.kr/{eid}'
        (folder / f'{eid}.json').write_text(json.dumps(event), encoding='utf-8')

    md = mon.summarize(events_dir=folder, use_model=use_model).path.read_text(encoding='utf-8')
    assert '바뀐 별표·서식 16개' in md
    if use_model:
        assert '15번 서식 고유 제목' in md
        assert '외 1개' in md and '16번 서식 고유 제목' not in md
        return
    assert '외 1개' not in md
    for event in kids:
        eid = event['event_id']
        [line] = [line for line in md.splitlines() if event['target']['item_name'] in line]
        assert f'`replay/{eid}.json`' in line
        if source := event['context'].get('source_url'):
            assert f'[법제처]({source})' in line


def test_prompt_is_capped_and_lists_extra_forms(tmp_path):
    parent = _event(tmp_path, 'p', chunk='\n'.join(f'+조문 줄 {i} ' + '가' * 50 for i in range(400)))
    kids = [
        _event(
            tmp_path,
            f'k{i}',
            parent='p',
            title=f'서식제목{i}',
            diff='\n'.join(f'+서식 줄 {j} ' + '나' * 60 for j in range(100)),
        )
        for i in range(46)
    ]
    prompt = summarize.build_prompt(summarize.Group(parent, kids), tmp_path)
    assert len(prompt) <= summarize.MAX_INPUT + 200
    assert '(이하 생략)' in prompt
    assert '서식제목0' in prompt and '서식제목45' in prompt  # titles are listed even for overflowing forms
    assert '제목만' in prompt


def test_group_attaches_children_and_orphans():
    p = {'event_id': 'p', 'source': 'legalize_law', 'context': {}}
    c = {'event_id': 'c', 'source': 'lawgo_forms', 'context': {'parent_event_id': 'p'}}
    o = {'event_id': 'o', 'source': 'lawgo_forms', 'context': {'parent_event_id': 'gone'}}
    w = {'event_id': 'w', 'source': 'x', 'change_type': 'collector_failing', 'context': {}}
    groups, warnings = summarize.group([p, c, o, w])
    assert [(g.parent['event_id'], [k['event_id'] for k in g.children]) for g in groups] == [('p', ['c']), ('o', [])]
    assert [x['event_id'] for x in warnings] == ['w']


# ---- Settings and CLI ----


def test_llm_settings_order(tmp_path, monkeypatch):
    mon_env, root_env = tmp_path / 'monitor.env', tmp_path / 'root.env'
    root_env.write_text(f'LAWBOT_LLM_BASE_URL=http://127.0.0.1:9/v1\nLAWBOT_LLM_API_KEY={TOKEN}\n', encoding='utf-8')
    monkeypatch.setattr(secrets, 'ENV_FILE', mon_env)
    monkeypatch.setattr(secrets, 'ROOT_ENV_FILE', root_env)
    for key in ('LAWBOT_LLM_BASE_URL', 'LAWBOT_LLM_API_KEY', 'LAW_MONITOR_SUMMARY_MODEL'):
        monkeypatch.delenv(key, raising=False)
    from law_monitor.llm import load_config

    cfg = load_config()
    assert (cfg.url, cfg.token, cfg.model) == ('http://127.0.0.1:9/v1', TOKEN, 'qwen3.8-27b-4bit')
    mon_env.write_text('LAWBOT_LLM_BASE_URL=http://127.0.0.1:10/v1\n', encoding='utf-8')
    assert load_config().url == 'http://127.0.0.1:10/v1'
    monkeypatch.setenv('LAWBOT_LLM_BASE_URL', 'http://127.0.0.1:11/v1')
    assert load_config().url == 'http://127.0.0.1:11/v1'
    root_env.write_text('', encoding='utf-8')
    monkeypatch.delenv('LAWBOT_LLM_BASE_URL')
    mon_env.write_text('', encoding='utf-8')
    assert load_config() is None
    assert secrets.law_oc() is None  # LAW_OC is not read from the repo's top-level .env


def test_llm_settings_ignore_retired_external_opt_in(tmp_path, monkeypatch):
    mon_env = tmp_path / 'monitor.env'
    monkeypatch.setattr(secrets, 'ENV_FILE', mon_env)
    monkeypatch.setattr(secrets, 'ROOT_ENV_FILE', tmp_path / 'missing.env')
    for key in ('LAWBOT_LLM_BASE_URL', 'LAWBOT_LLM_API_KEY', 'LAWBOT_LLM_ALLOW_EXTERNAL'):
        monkeypatch.delenv(key, raising=False)
    from law_monitor.llm import load_config

    mon_env.write_text(
        f'LAWBOT_LLM_BASE_URL=http://127.0.0.1:9/v1\nLAWBOT_LLM_API_KEY={TOKEN}\nLAWBOT_LLM_ALLOW_EXTERNAL=1\n',
        encoding='utf-8',
    )
    assert load_config().url == 'http://127.0.0.1:9/v1'
    mon_env.write_text(
        f'LAWBOT_LLM_BASE_URL=https://api.example.com/v1\nLAWBOT_LLM_API_KEY={TOKEN}\nLAWBOT_LLM_ALLOW_EXTERNAL=1\n',
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match=r'http://127\.0\.0\.1:<포트>/v1'):
        load_config()


def test_summary_does_not_use_embedding_server_credentials(monkeypatch):
    from law_monitor.llm import load_config

    monkeypatch.setenv('LAWBOT_MODEL_SERVER', 'http://127.0.0.1:9')
    monkeypatch.setenv('LAWBOT_MODEL_TOKEN', TOKEN)
    assert load_config() is None
    monkeypatch.setenv('LAWBOT_LLM_BASE_URL', 'http://127.0.0.1:10/v1')
    with pytest.raises(ValueError, match='LAWBOT_LLM_API_KEY'):
        load_config()


def test_summary_ignores_separate_reasoning():
    def handler(request):
        return httpx.Response(
            200,
            json={'choices': [{'message': {'content': 'public summary', 'reasoning': 'private reasoning'}}]},
        )

    http = HttpClient(transport=httpx.MockTransport(handler), retries=1, min_interval=0)
    client = ChatClient(LLMConfig('http://127.0.0.1:9/v1', TOKEN, 'qwen3.8-27b-4bit'), http)
    assert client.complete('system', 'user').text == 'public summary'


def test_summarize_requires_model_settings(tmp_path):
    mon = make_monitor(tmp_path, make_config(), llm=None)
    with pytest.raises(MissingSecret, match='LAWBOT_LLM_BASE_URL'):
        mon.summarize()


def test_cli_daily(tmp_path, legalize, monkeypatch, capsys):
    monkeypatch.setenv('LAW_OC', 'TESTOC77')
    monkeypatch.setenv('LAWBOT_LLM_BASE_URL', 'http://127.0.0.1:9/v1')
    monkeypatch.setenv('LAWBOT_LLM_API_KEY', TOKEN)
    cfg = tmp_path / 'targets.yaml'
    cfg.write_text(
        f'repos: {{legalize-kr: "{legalize.url}", admrule-kr: "file:///none"}}\n'
        'admrules: {names: [], keyword_rules: []}\n',
        encoding='utf-8',
    )
    base = ['--home', str(tmp_path / 'h'), '--config', str(cfg)]
    assert cli.main([*base, 'bootstrap', '--only', 'legalize_law']) == 0
    assert cli.main([*base, 'daily', '--only', 'legalize_law']) == 0  # no new events -> no model calls
    out = capsys.readouterr().out
    assert 'collectors=1 ok=1 failed=0 events=0' in out and 'summaries/' in out
    md = next((tmp_path / 'h' / 'data' / 'summaries').glob('*.md')).read_text(encoding='utf-8')
    assert '새 변경 없음' in md and 'collectors=1 ok=1 failed=0 events=0' in md

    monkeypatch.delenv('LAWBOT_LLM_BASE_URL')
    monkeypatch.setattr(secrets, 'ENV_FILE', tmp_path / 'none.env')
    monkeypatch.setattr(secrets, 'ROOT_ENV_FILE', tmp_path / 'none.env')
    assert cli.main([*base, 'daily', '--only', 'legalize_law']) == 2  # collects but refuses to summarize
    assert 'LAWBOT_LLM_BASE_URL' in capsys.readouterr().err
    runs = (
        __import__('sqlite3')
        .connect(tmp_path / 'h' / 'data' / 'state.db')
        .execute("select count(*) from runs where mode = 'normal'")
        .fetchone()[0]
    )
    assert runs == 2


def test_cli_daily_runs_checks_before_summary(tmp_path, legalize, monkeypatch, capsys):
    """daily: collect -> checks -> summarize. Check result lines go to the '점검' section of the summary md; 1 (needs review) is normal, anything else fails."""
    import sys

    monkeypatch.setenv('LAW_OC', 'TESTOC77')
    monkeypatch.setenv('LAWBOT_LLM_BASE_URL', 'http://127.0.0.1:9/v1')
    monkeypatch.setenv('LAWBOT_LLM_API_KEY', TOKEN)
    differ = repr([sys.executable, '-c', 'import sys; print("articles same=no changed=6"); sys.exit(1)'])
    cfg = tmp_path / 'targets.yaml'
    cfg.write_text(
        f'repos: {{legalize-kr: "{legalize.url}", admrule-kr: "file:///none"}}\n'
        'admrules: {names: [], keyword_rules: []}\n'
        f'checks: [{{name: 챗봇 조문 데이터, command: {differ}}}]\n',
        encoding='utf-8',
    )
    base = ['--home', str(tmp_path / 'h'), '--config', str(cfg)]
    assert cli.main([*base, 'bootstrap', '--only', 'legalize_law']) == 0
    assert cli.main([*base, 'daily', '--only', 'legalize_law']) == 0
    assert '챗봇 조문 데이터 — 확인 필요: articles same=no changed=6' in capsys.readouterr().out
    summaries = tmp_path / 'h' / 'data' / 'summaries'
    first = set(summaries.glob('*.md'))
    md = next(iter(first)).read_text(encoding='utf-8')
    assert '## 점검' in md and '- 챗봇 조문 데이터 — 확인 필요: `articles same=no changed=6`' in md

    broken = repr([sys.executable, '-c', 'import sys; sys.exit(3)'])
    cfg.write_text(cfg.read_text(encoding='utf-8').replace(differ, broken), encoding='utf-8')
    assert cli.main([*base, 'daily', '--only', 'legalize_law']) == 1  # a failed check fails daily
    # a second run on the same day writes <date>-HHMMSS.md; the real clock is used, so pick the newly created file instead of naming the date
    second = set(summaries.glob('*.md')) - first
    assert len(second) == 1, second
    md = second.pop().read_text(encoding='utf-8')
    assert '- 챗봇 조문 데이터 — 점검 실패: `(출력 없음, 종료 코드 3)`' in md


def test_fixed_now_is_kst():
    assert FIXED_NOW.utcoffset().total_seconds() == 9 * 3600
