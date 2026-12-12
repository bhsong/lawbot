"""Tests for the held-out calculator router evaluation."""

import json
from datetime import datetime
from hashlib import sha256

import httpx
import pytest

from fakes import intercept_probes
from lawbot_tools import eval_calc_router as evaluator

CASE = {
    'question': '퇴직금을 계산하려면 어떤 정보가 필요한가요?',
    'calculator': 'severance_pay',
    'kind': 'missing',
    'status': 'guidance',
    'expected_results': None,
    'basis': '합성 시험',
}
COMMIT = 'f' * 40


def fixture_file(tmp_path, count=60):
    path = tmp_path / 'synthetic.json'
    raw = json.dumps([CASE | {'id': f'T{i:03d}'} for i in range(count)], ensure_ascii=False).encode()
    path.write_bytes(raw)
    return path, sha256(raw).hexdigest()


def install_transport(monkeypatch, on_post=None, concurrency=(1, 1), versions=('0.31.2', '0.31.2')):
    probes = 0
    requests = []
    client = httpx.Client
    posts = 0

    def reply(request):
        nonlocal posts, probes
        requests.append(request)
        assert request.headers['authorization'] == 'Bearer fixture-token'
        if request.url.path == '/v1/models':
            concurrent = concurrency[min(probes, len(concurrency) - 1)]
            mlx_lm_version = versions[min(probes, len(versions) - 1)]
            probes += 1
            return httpx.Response(
                200,
                json={
                    'data': [
                        {
                            'id': 'pro',
                            'revision': 'sha256:fixture',
                            'max_concurrent': concurrent,
                            'mlx_lm_version': mlx_lm_version,
                        }
                    ]
                },
            )
        assert request.url.path == '/v1/chat/completions'
        posts += 1
        system = json.loads(request.content)['messages'][0]['content']
        content = 'severance_pay' if system.startswith('계산 질문 분류기') else ''
        if on_post and (response := on_post(request, posts)) is not None:
            return response
        return httpx.Response(
            200,
            json={
                'id': 'route',
                'object': 'chat.completion',
                'created': 0,
                'model': 'pro',
                'choices': [
                    {
                        'index': 0,
                        'message': {
                            'role': 'assistant',
                            'content': content,
                        },
                        'finish_reason': 'stop',
                    }
                ],
            },
        )

    class MockClient(client):
        def __init__(self, **kwargs):
            super().__init__(**kwargs, transport=httpx.MockTransport(reply))

    monkeypatch.setattr(evaluator.httpx, 'Client', MockClient)
    intercept_probes(monkeypatch, reply)
    monkeypatch.setattr(
        evaluator, '_heldout_settings', lambda: ('http://127.0.0.1:19/v1', 'fixture-token', 'pro', False)
    )
    monkeypatch.setattr(evaluator, '_heldout_guard', lambda: 1)
    monkeypatch.setattr(evaluator, '_webapp_commit', lambda: COMMIT)
    monkeypatch.setattr(evaluator, 'calculator_compatibility', lambda path: {'severance_pay': ()})
    monkeypatch.setattr(evaluator.service, 'load_app', lambda *args: pytest.fail('must not initialize the app'))
    return requests


def test_heldout_router_only_complete_run(monkeypatch, tmp_path):
    fixture, digest = fixture_file(tmp_path)
    output = tmp_path / 'report.json'
    requests = install_transport(monkeypatch)

    assert evaluator._live_heldout(fixture, digest, output) == 0
    report = json.loads(output.read_text())
    assert report['status'] == 'completed'
    assert report['valid'] is True and report['before'] == report['after']
    assert report['before']['fixture_sha256'] == digest
    assert report['before']['webapp_commit'] == COMMIT
    assert report['before']['model'] == {'id': 'pro', 'revision': 'sha256:fixture'}
    assert report['before']['generation_server_mlx_lm_version'] == '0.31.2'
    assert report['before']['server_max_concurrent'] == 1
    assert report['inference_posts'] == 2 * len(report['routes']) == 120
    assert all(row['classification_match'] and row['reason'] == 'missing_required' for row in report['routes'])
    assert [req.method for req in requests] == ['GET', *(['POST'] * 120), 'GET']
    assert all(req.url.port == 19 and req.url.path != '/health' for req in requests)
    for index, req in enumerate(requests[1:-1]):
        body = json.loads(req.content)
        assert body['model'] == 'pro'
        select = index % 2 == 0
        assert body['messages'][-1]['content'] == CASE['question'] + ('' if select else '\n\n(숫자 없음)')
        assert body['max_tokens'] == (12 if select else 80) and body['temperature'] == 0
        assert body['stream'] is False and body['chat_template_kwargs'] == {'enable_thinking': False}
        assert req.extensions['timeout']['read'] == 300


@pytest.mark.parametrize('failure', ['http_error', 'invalid_response', 'read_timeout'])
def test_heldout_stops_and_keeps_partial_json(monkeypatch, tmp_path, failure):
    fixture, digest = fixture_file(tmp_path)
    output = tmp_path / 'report.json'

    def fail_second(request, count):
        if count != 3:
            return None
        checkpoint = json.loads(output.read_text())
        assert checkpoint['inference_posts'] == 3
        assert [row['id'] for row in checkpoint['routes']] == ['T000']
        if failure == 'http_error':
            return httpx.Response(503, json={'error': {'message': 'private failure details'}})
        if failure == 'invalid_response':
            return httpx.Response(200, json={'choices': []})
        raise httpx.ReadTimeout('private failure details', request=request)

    requests = install_transport(monkeypatch, fail_second)
    assert evaluator._live_heldout(fixture, digest, output) == 2
    report = json.loads(output.read_text())
    assert report['status'] == 'stopped' and report['valid'] is False and report['after'] is None
    assert report['stop_reason'] == failure
    assert report['inference_posts'] == 3
    assert report['routes'][0]['classification_match']
    assert 'private failure details' not in output.read_text()
    assert [req.method for req in requests] == ['GET', 'POST', 'POST', 'POST']


def test_heldout_rejects_oversized_fixture_before_api(monkeypatch, tmp_path):
    fixture, digest = fixture_file(tmp_path, count=61)
    output = tmp_path / 'report.json'
    requests = install_transport(monkeypatch)
    assert evaluator._live_heldout(fixture, digest, output) == 2
    report = json.loads(output.read_text())
    assert report['stop_reason'] == 'fixture_invalid' and report['inference_posts'] == 0
    assert not requests


def test_heldout_invalidates_report_if_fixture_bytes_change(monkeypatch, tmp_path):
    fixture, digest = fixture_file(tmp_path)
    output = tmp_path / 'report.json'

    def mutate_at_end(request, count):
        if count == 120:
            fixture.write_bytes(fixture.read_bytes() + b'\n')

    install_transport(monkeypatch, mutate_at_end)
    assert evaluator._live_heldout(fixture, digest, output) == 2
    report = json.loads(output.read_text())
    assert report['status'] == 'completed' and report['valid'] is False
    assert report['before']['fixture_sha256'] != report['after']['fixture_sha256']
    assert report['stop_reason'] == 'configuration_changed'


def test_heldout_pressure_stop_does_not_send_next_post(monkeypatch, tmp_path):
    fixture, digest = fixture_file(tmp_path)
    output = tmp_path / 'report.json'
    requests = install_transport(monkeypatch)
    levels = iter([1, 1, 1, 4])

    def guard():
        level = next(levels)
        if level == 4:
            raise evaluator._HeldoutStop('critical_memory_pressure')
        return level

    monkeypatch.setattr(evaluator, '_heldout_guard', guard)
    assert evaluator._live_heldout(fixture, digest, output) == 2
    report = json.loads(output.read_text())
    assert report['stop_reason'] == 'critical_memory_pressure'
    assert report['inference_posts'] == 2 * len(report['routes']) == 2
    assert [req.method for req in requests] == ['GET', 'POST', 'POST']


def test_heldout_requires_exact_guidance_reason_and_no_results():
    row = {'classification_match': True, 'status': 'guidance', 'reason': 'ambiguous_input', 'results': {}}
    assert not evaluator._heldout_score(CASE, row)['classification_match']
    assert evaluator._heldout_score(CASE | {'kind': 'ambiguous'}, row)['classification_match']
    row['results'] = {'퇴직금': 10}
    assert not evaluator._heldout_score(CASE | {'kind': 'ambiguous'}, row)['classification_match']


def test_heldout_rejects_critical_pressure_and_maintenance_window(monkeypatch):
    monkeypatch.setattr(evaluator.subprocess, 'check_output', lambda *args, **kwargs: '4\n')
    with pytest.raises(evaluator._HeldoutStop, match='critical_memory_pressure'):
        evaluator._heldout_guard(datetime(2026, 11, 12, 5, 30, tzinfo=evaluator.SEOUL))
    with pytest.raises(evaluator._HeldoutStop, match='maintenance_window'):
        evaluator._heldout_guard(datetime(2026, 11, 12, 6, 20, tzinfo=evaluator.SEOUL))


def test_new_heldout_fixture_is_pinned_and_valid():
    fixture, digest, count = evaluator.HELDOUT_SUITES['calc-pr3-heldout']
    rows = evaluator._heldout_cases(fixture.read_bytes(), digest, count)
    assert len(rows) == count == 52
    assert {row['kind'] for row in rows} >= {'calculated', 'missing', 'ambiguous', 'lookup', 'general', 'unsupported'}


@pytest.mark.parametrize(
    'card',
    [
        {'id': 'other', 'revision': 'sha256:other'},
        {'id': 'pro'},
        {'id': 'pro', 'revision': 'sha256:fixture', 'max_concurrent': 1},
    ],
)
def test_heldout_requires_generation_id_and_revision_without_loaded(monkeypatch, card):
    monkeypatch.setattr(evaluator.service, 'generation_models', lambda client: [card])
    with pytest.raises(evaluator._HeldoutStop, match='pro_not_ready'):
        evaluator._heldout_configuration(object(), 'pro', 'fixture', 'articles')


def test_external_generation_has_no_revision_or_models_probe(monkeypatch):
    monkeypatch.setattr(
        evaluator.service, 'generation_models', lambda client: pytest.fail('must not probe external models')
    )
    monkeypatch.setattr(evaluator, '_webapp_commit', lambda: COMMIT)
    configuration = evaluator._heldout_configuration(object(), 'pro', 'fixture', 'articles', external=True)
    assert configuration['model'] == {'id': 'pro', 'revision': None}
    assert configuration['server_max_concurrent'] is None
    assert configuration['generation_server_mlx_lm_version'] is None


def test_heldout_uses_common_generation_endpoint_and_dedicated_key(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(evaluator.envfile, 'load', lambda: None)
    monkeypatch.setattr(
        evaluator.deploy,
        'get_profile',
        lambda: SimpleNamespace(name='v5', model=SimpleNamespace(key='pro', model='pro')),
    )
    monkeypatch.setenv('LAWBOT_LLM_BASE_URL', 'http://127.0.0.1:19/v1')
    monkeypatch.setenv('LAWBOT_LLM_API_KEY', 'generation-only-secret')
    monkeypatch.setenv('LAWBOT_MODEL_TOKEN', 'embedding-only-secret')
    assert evaluator._heldout_settings() == ('http://127.0.0.1:19/v1', 'generation-only-secret', 'pro', False)


@pytest.mark.parametrize('concurrency', [(None, 1), (1, None), (1, 2)])
def test_heldout_rejects_missing_or_changed_concurrency(monkeypatch, tmp_path, concurrency):
    fixture, digest = fixture_file(tmp_path)
    output = tmp_path / 'report.json'
    requests = install_transport(monkeypatch, concurrency=concurrency)
    assert evaluator._live_heldout(fixture, digest, output) == 2
    report = json.loads(output.read_text())
    assert report['valid'] is False
    if concurrency[0] is None:
        assert [request.method for request in requests] == ['GET']
    elif concurrency[1] is None:
        assert report['status'] == 'stopped'
    else:
        assert report['stop_reason'] == 'configuration_changed'


@pytest.mark.parametrize('versions', [(None, '0.31.2'), ('0.31.2', None), ('0.31.2', '0.32.0')])
def test_heldout_rejects_missing_or_changed_version(monkeypatch, tmp_path, versions):
    fixture, digest = fixture_file(tmp_path)
    output = tmp_path / 'report.json'
    requests = install_transport(monkeypatch, versions=versions)
    assert evaluator._live_heldout(fixture, digest, output) == 2
    report = json.loads(output.read_text())
    assert report['valid'] is False
    if versions[0] is None:
        assert [request.method for request in requests] == ['GET']
    elif versions[1] is None:
        assert report['status'] == 'stopped'
    else:
        assert report['stop_reason'] == 'configuration_changed'
