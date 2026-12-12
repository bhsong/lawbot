"""Request log JSONL (service.log_request), error type classification and log_summary.

Runs with a fake retriever, sLLM and model server (no model files). Logs are written only under tmp_path.
"""

import json

import pytest

import lawbot.service as service
from chat_support import run
from fakes import FakeLLM, FakeRetriever
from lawbot.api_client import ModelLoadError, ModelServerError, ModelServerTimeout
from lawbot_tools import log_summary

QUESTION = '해고 예고 없이 해고되면 어떻게 하나요 고유문구XYZ'  # question text that must never appear in the log


@pytest.fixture
def log(env, tmp_path):
    path = tmp_path / 'logs' / 'requests.jsonl'
    env.setenv('LAWBOT_REQUEST_LOG', str(path))
    return path


def lines(path):
    return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines()]


CHUNKS = ['【결론】', '예고해야', ' 합니다.']


def local_app(env, llm=FakeLLM, resident=2):
    env.setattr(FakeLLM, 'chunks', CHUNKS)  # unaffected by values other tests changed
    env.setattr(service, 'Retriever', FakeRetriever)
    env.setattr(service, 'LLM', llm)
    return service.load_app()


def test_one_line_per_question_without_text(env, log):
    a = local_app(env)
    for _ in range(2):
        list(service.ask(a, QUESTION))
    rows = lines(log)
    assert len(rows) == 2 and len({r['request_id'] for r in rows}) == 2
    r = rows[0]
    assert (r['status'], r['error_type'], r['mode'], r['profile'], r['model']) == ('ok', None, 'api', 'v4', 'pro')
    assert 'fmt' not in r
    assert r['search_ms'] is not None and r['total_ms'] >= r['search_ms'] and r['rerank_ms'] is None
    assert {'ttft_ms', 'load_ms', 'prompt_tokens', 'gen_tokens', 'peak_gb', 'finish', 'caller', 'ts'} <= set(r)
    text = log.read_text(encoding='utf-8')
    # no question, answer or article
    assert '고유문구XYZ' not in text and '예고해야' not in text and '해고의 예고' not in text


def test_log_without_format_and_disabled(env, log, tmp_path):
    a = local_app(env)
    list(service.ask(a, QUESTION))
    assert 'fmt' not in lines(log)[0]
    # an empty value disables logging (the path is read at startup, so from a new app on)
    env.setenv('LAWBOT_REQUEST_LOG', '')
    list(service.ask(a, QUESTION))
    assert len(lines(log)) == 2
    list(service.ask(local_app(env), QUESTION))
    assert len(lines(log)) == 2


def test_default_path_is_gitignored():
    assert service.REQUEST_LOG_DIR == service.ROOT / 'logs'
    assert 'logs/' in (service.ROOT / '.gitignore').read_text(encoding='utf-8').splitlines()


def test_default_log_is_monthly(env, tmp_path):
    # default (no LAWBOT_REQUEST_LOG): logs/requests-YYYY-MM.jsonl, a new file each month
    env.delenv('LAWBOT_REQUEST_LOG')
    env.setattr(service, 'REQUEST_LOG_DIR', tmp_path)
    assert service.request_log_path() == tmp_path
    a = local_app(env)
    env.setattr(service, 'month', lambda: '2026-11')
    list(service.ask(a, QUESTION))
    env.setattr(service, 'month', lambda: '2026-12')
    list(service.ask(a, QUESTION))
    assert sorted(p.name for p in tmp_path.iterdir()) == ['requests-2026-11.jsonl', 'requests-2026-12.jsonl']
    assert len(lines(tmp_path / 'requests-2026-11.jsonl')) == 1


def test_log_summary_reads_monthly_and_legacy(env, tmp_path, capsys):
    from lawbot_tools import log_summary

    env.delenv('LAWBOT_REQUEST_LOG')
    env.setattr(service, 'REQUEST_LOG_DIR', tmp_path)
    row = {'status': 'ok', 'mode': 'api', 'model': 'pro', 'caller': 'lawbot-app', 'ts': '2026-11-02T00:00:00+0900'}
    row |= {f'{k}_ms': 1000 for k in service.MS_FIELDS} | {'peak_gb': 1.0, 'finish': 'stop'}
    for name in ('requests.jsonl', 'requests-2026-11.jsonl', 'requests-2026-12.jsonl'):  # old file + monthly
        (tmp_path / name).write_text(json.dumps(row) + '\n', encoding='utf-8')
    log_summary.main([])
    assert '요청 3건' in capsys.readouterr().out


def test_generation_error(env, log, capsys):
    a = local_app(env)
    env.setattr(FakeLLM, 'chunks', ['【결론】', RuntimeError('생성 실패')])
    r = run(a, QUESTION)
    assert r.error.startswith('답변을 생성하지 못했습니다')  # user message
    captured = capsys.readouterr()
    assert '생성 실패' not in captured.out + captured.err
    r = lines(log)[-1]
    assert (r['status'], r['error_type']) == ('error', 'generation')
    assert r['failure'] == {
        'stage': 'generation',
        'request_id': r['request_id'],
        'exception': 'RuntimeError',
        'status_code': None,
    }
    assert str(r['failure']) in captured.out


def test_model_load_error(env, log, tmp_path):
    system = tmp_path / 'system.txt'
    system.write_text('test system')
    env.setenv('LAWBOT_PRO_SYSTEM', str(system))
    app = local_app(env)
    system.unlink()
    r = run(app, QUESTION)
    assert r.error.startswith('Lawbot Pro 모델을 불러오지 못했습니다')
    assert (lines(log)[-1]['status'], lines(log)[-1]['error_type']) == ('error', 'model_load')


def test_rerank_error(env, log, capsys):
    a = local_app(env)

    class Broken:
        candidates = 3

        def rerank(self, *a, **kw):
            raise RuntimeError('리랭커 점수 오류')

    a.reranker = Broken()
    r = run(a, QUESTION)
    assert r.error.startswith('조문 순위를 매기지 못했습니다') and not r.text  # not reverted to embedding rank
    captured = capsys.readouterr()
    assert '리랭커 점수 오류' not in captured.out + captured.err
    r = lines(log)[-1]
    assert (r['error_type'], r['reranker']) == ('rerank', True) and r['search_ms'] is not None
    assert r['failure'] == {
        'stage': 'rerank',
        'request_id': r['request_id'],
        'exception': 'RuntimeError',
        'status_code': None,
    }
    assert str(r['failure']) in captured.out


def test_cancelled(env, log):
    gen = service.ask(local_app(env), QUESTION)
    next(gen)  # until the first token
    gen.close()  # stop button
    assert lines(log)[-1]['status'] == 'cancelled'


@pytest.mark.parametrize(
    'e,stage,kind',
    [
        (ConnectionError('x'), 'load', 'model_server'),
        (ModelServerError('x', 401), 'search', 'model_server'),
        (ModelServerError('x', 503), 'generation', 'model_server'),
        # a gap between response chunks exceeded the limit
        (ModelServerTimeout('x'), 'generation', 'model_server_timeout'),
        (ModelServerTimeout('x'), 'rerank', 'model_server_timeout'),
        (ModelServerError('x', 500), 'rerank', 'rerank'),  # server-side computation errors map to the stage
        (ModelLoadError('x'), 'generation', 'model_load'),  # the server could not load the model on the first request
        (ModelServerError('x', 404), 'generation', 'config'),  # model id unknown to the server
        (FileNotFoundError('x'), 'load', 'model_load'),
        (RuntimeError('x'), 'generation', 'generation'),
    ],
)
def test_error_type(e, stage, kind):
    assert service.error_type(e, stage) == kind


def test_server_down_is_model_server(env, log):
    """A model server disconnect during generation has error type model_server (the screen says the model server is not ready)."""
    a = local_app(env)
    run(a, QUESTION)
    assert lines(log)[-1]['mode'] == 'api' and lines(log)[-1]['status'] == 'ok'
    env.setattr(FakeLLM, 'chunks', [ConnectionError('모델 서버에 연결할 수 없습니다')])
    assert run(a, QUESTION).error.startswith('모델 서버가 준비되지 않았습니다')
    r = lines(log)[-1]
    assert (r['status'], r['error_type'], r['mode']) == ('error', 'model_server', 'api')


@pytest.mark.parametrize(
    'error,kind,shown',
    [
        (
            ModelServerTimeout('모델 서버가 300초 동안 응답하지 않았습니다'),
            'model_server_timeout',
            '모델 서버 응답이 없습니다',
        ),
        (
            ModelServerError('생성 API 준비 중', 503),
            'model_server',
            '모델 서버가 준비되지 않았습니다',
        ),
    ],
)
def test_timeout_and_unavailable_are_logged_and_shown(env, log, error, kind, shown):
    a = local_app(env)
    env.setattr(FakeLLM, 'chunks', [error])
    assert run(a, QUESTION).error.startswith(shown)
    r = lines(log)[-1]
    assert (r['status'], r['error_type']) == ('error', kind)


# ---- log_summary ----
def test_log_summary(env, log, capsys):
    a = local_app(env)
    for _ in range(3):
        list(service.ask(a, QUESTION))
    with log.open('a', encoding='utf-8') as f:
        f.write(
            json.dumps(
                {
                    'ts': '2026-10-01T00:00:00',
                    'request_id': 'x',
                    'mode': 'remote',
                    'caller': 'lawbot-app',
                    'profile': 'v4',
                    'model': 'pro',
                    'status': 'error',
                    'error_type': 'model_server',
                    'total_ms': 5,
                }
            )
            + '\n{"깨진 줄\n'
        )
    log_summary.main([str(log)])
    out = capsys.readouterr().out
    assert '요청 4건' in out and 'ok 3' in out and 'error 1' in out and '읽지 못한 줄 1' in out
    assert '[api · pro] 성공 3건' in out and 'search' in out and 'p95' in out
    assert '오류 유형: model_server 1' in out
    log_summary.main([str(log), '--caller', 'lawbot-app'])
    out = capsys.readouterr().out
    assert '요청 1건' in out
    with pytest.raises(SystemExit, match='요청 로그가 없습니다'):
        log_summary.main([str(log.with_name('없음.jsonl'))])


def test_log_has_citation_summary_without_text(env, log):
    """Only the refusal flag and counts per citation verdict are stored (no article numbers or content)."""
    a = local_app(env)
    env.setattr(FakeLLM, 'chunks', ['【결론】예고해야 합니다.\n【근거 조문】\n근로기준법 제26조, 제99조'])
    list(service.ask(a, QUESTION))
    r = lines(log)[-1]
    assert (r['refused'], r['n_cited'], r['cite_ok'], r['cite_nonexistent'], r['cite_outside']) == (False, 2, 1, 1, 0)
    assert '제99조' not in log.read_text(encoding='utf-8')
    env.setattr(FakeLLM, 'chunks', ['【결론】제공된 조문에서 근거를 찾을 수 없습니다.'])
    list(service.ask(a, QUESTION))
    assert lines(log)[-1]['refused'] is True and lines(log)[-1]['n_cited'] == 0


def test_log_summary_ignores_retired_fields(tmp_path, capsys):
    row = {
        'status': 'ok',
        'mode': 'api',
        'model': 'pro',
        'search_ms': 1000,
        'peak_gb': None,
        'finish': 'stop',
        'cache_mode': 'on',
        'sug' + 'gestion_count': 2,
    }
    path = tmp_path / 'requests.jsonl'
    path.write_text(json.dumps(row) + '\n', encoding='utf-8')
    log_summary.main([str(path)])
    output = capsys.readouterr().out
    assert '요청 1건 · ok 1' in output
    assert '[api · pro] 성공 1건' in output
    assert '1.00초' in output
    assert '정확 일치' not in output
