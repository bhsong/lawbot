"""Run the fixed legal reasoning validation set separately from the standard eval."""

import argparse
import csv
import fcntl
import hashlib
import json
import logging
import os
import subprocess
import sys
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from openai import OpenAI

from lawbot import deploy, envfile, llm, manifest, service, settings
from lawbot.api_client import REQUEST_ID, ModelServerClient, ReadinessBudget
from lawbot.citation import citations, hit_key, refused
from lawbot.inference import failure_fields
from lawbot.paths import DATA, ROOT
from lawbot_common.llm_endpoint import generation_model
from lawbot_common.model_use import keep_models_in_use

QUESTIONS = DATA / 'v5' / 'qa_reasoning_val.csv'
CONNECTION_KEYS = (
    'LAWBOT_MODEL_SERVER',
    'LAWBOT_MODEL_TOKEN',
    'LAWBOT_LLM_BASE_URL',
    'LAWBOT_LLM_API_KEY',
    'LAWBOT_LLM_ALLOW_EXTERNAL',
)


def evaluation_env(output):
    """Use the fixed development profile, taking only connection values from the environment."""
    envfile.load()
    example = ROOT / '.env.dev.example'
    env = envfile.parse(example.read_text(encoding='utf-8'), example.name)
    connection = {key: os.environ.get(key, '') for key in CONNECTION_KEYS}
    env.update(connection)
    if 'LAWBOT_MODEL_SERVER_WAIT' in os.environ:
        env['LAWBOT_MODEL_SERVER_WAIT'] = os.environ['LAWBOT_MODEL_SERVER_WAIT']
    env.update(LAWBOT_REQUEST_LOG=str(output / 'requests.jsonl'), LAWBOT_MODEL_READ_TIMEOUT='300')
    return env, tuple(connection[key] for key in CONNECTION_KEYS if key != 'LAWBOT_LLM_ALLOW_EXTERNAL')


def load_questions():
    with QUESTIONS.open(encoding='utf-8-sig', newline='') as source:
        return list(csv.DictReader(source))


def run_questions(app, rows, output):
    """Record every response and stop on a request failure without retrying."""
    groups = defaultdict(Counter)
    overall = Counter()
    for row in rows:
        result = {k: row[k] for k in ('id', 'error_type', 'question', 'article_ids')}
        error = 'missing_completion'
        try:
            with closing(service.ask(app, row['question'])) as stream:
                for stage, hits, raw, stats in stream:
                    if stage == 'done':
                        error = None if raw.strip() else 'empty_answer'
                        break
        except service.AskError as exc:
            print(
                json.dumps(result | {'error': exc.kind, 'stage': exc.stage}, ensure_ascii=False),
                file=output,
                flush=True,
            )
            raise
        if error:
            print(json.dumps(result | {'error': error}, ensure_ascii=False), file=output, flush=True)
            print(f'{row["id"]} 실패 ({error})', flush=True)
            return None

        reference = set(row['article_ids'].split('|'))
        context = [hit_key(hit) for hit in hits]
        cited = [f'{law} {article}' if law else article for law, article in citations(raw)]
        is_refusal = refused(raw)
        scores = {
            'all_reference_retrieved': reference.issubset(context),
            'all_reference_cited': not is_refusal and reference.issubset(cited),
            'refused': is_refusal,
        }
        result.update(
            scores,
            context=context,
            cited=cited,
            answer=raw,
            finish=stats.get('finish'),
            total_seconds=stats.get('total'),
            peak_memory_gb=stats.get('peak_gb'),
            request_id=stats.get('request_id'),
        )
        print(json.dumps(result, ensure_ascii=False), file=output, flush=True)
        counts = {'questions': 1, **{name: int(value) for name, value in scores.items()}}
        groups[row['error_type']].update(counts)
        overall.update(counts)
        print(f'{row["id"]} 완료 ({stats.get("total", 0):.1f}초)', flush=True)
    return {'overall': dict(overall), 'by_error_type': {name: dict(counts) for name, counts in groups.items()}}


def snapshot(cfg, client, *, preflight=False, extra_files=None):
    """Read runtime metadata without issuing an inference request."""
    if preflight and time(6, 20) <= datetime.now(ZoneInfo('Asia/Seoul')).time() <= time(6, 50):
        raise RuntimeError('조문 자동 갱신 시간대입니다.')
    budget = ReadinessBudget(cfg.server_wait) if preflight else None
    if budget is not None:
        model_client = ModelServerClient(cfg.model_server, cfg.model_token, http=client)
        budget.poll(lambda timeout: model_client.ready(timeout=timeout) or None, '모델 서버')
    health = client.get('/health?runtime=1', timeout=10 if budget is None else budget.timeout())
    health.raise_for_status()
    health = health.json()
    if not health.get('ready') or not health.get('commit'):
        raise RuntimeError('임베딩 모델 서버 준비 상태와 커밋을 확인하세요.')
    listing = client.get('/v1/models', timeout=10 if budget is None else budget.timeout())
    listing.raise_for_status()
    models = {model['id']: model for model in listing.json()['data']}
    profile, rr, dc = cfg.profile, cfg.reranker, cfg.decree
    spec = profile.model
    with OpenAI(
        base_url=cfg.llm_url,
        api_key=cfg.llm_key,
        max_retries=0,
        timeout=10,
        http_client=httpx.Client(trust_env=False),
    ) as generation:
        chat = None
        if not cfg.llm_external:
            chat = (
                service.generation_models(generation)
                if budget is None
                else service.wait_generation_models(generation, budget)
            )
    missing = service.missing_models(models.values(), profile, rr, chat_available=chat)
    if missing:
        raise RuntimeError('평가에 필요한 모델 id와 종류를 확인하세요.')
    models = [
        {k: models[mid][k] for k in ('id', 'type', 'loaded', 'revision')} for mid in (profile.emb_model, rr.model)
    ]
    if any(not model['revision'] or (preflight and not model['loaded']) for model in models):
        raise RuntimeError('임베딩·리랭커 모델의 revision과 상주 상태를 확인하세요.')
    chat_model = {} if cfg.llm_external else generation_model(chat, spec.model)
    if preflight and chat_model.get('loaded', True) is not True:
        raise RuntimeError('상주 중인 생성 모델만 사용할 수 있습니다.')
    if not cfg.llm_external and not chat_model.get('revision'):
        raise RuntimeError('생성 모델 revision을 확인하세요.')
    if not cfg.llm_external and not chat_model.get('mlx_lm_version'):
        raise RuntimeError('생성 서버 mlx_lm_version을 확인하세요.')
    models.append({'id': spec.model, 'revision': chat_model.get('revision')})
    law, combined = deploy.article_paths('v5', {})
    data = manifest.load(combined)
    if not data or not data.get('dataset_version'):
        raise RuntimeError('v5 조문 매니페스트를 확인하세요.')
    files = (
        law,
        combined,
        profile.system_file,
        *(extra_files if extra_files is not None else (QUESTIONS, Path(__file__))),
    )
    return {
        'webapp_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'model_server_commit': health['commit'],
        'server_max_concurrent': chat_model.get('max_concurrent'),
        'generation_server_mlx_lm_version': chat_model.get('mlx_lm_version'),
        'models': models,
        'dataset_version': data['dataset_version'],
        'sha256': {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files},
        'profile': profile.name,
        'temperature': llm.TEMPERATURE,
        'max_tokens': 1024,
        'read_timeout': cfg.read_timeout,
        'embedding_max_seq': profile.max_seq,
        'law_top_k': service.TOP_K,
        'reranker': asdict(rr),
        'decree': asdict(dc),
    }


def comparable(snapshot):
    return snapshot | {'models': [{k: v for k, v in model.items() if k != 'loaded'} for model in snapshot['models']]}


def redact(text, sensitive):
    for value in sorted({value.strip() for value in sensitive if value.strip()}, key=len, reverse=True):
        text = text.replace(value, '<비공개>')
    return text


def report_failure(stage, exc, output, *, request_id=None):
    """Log only failure metadata, even when a server echoes the prompt."""
    details = json.dumps(failure_fields(stage, exc, request_id), ensure_ascii=False) + '\n'
    print(details, file=sys.stderr, end='')
    if output is not None:
        try:
            (output / 'failure.txt').write_text(details, encoding='utf-8')
        except OSError as write_error:
            print(f'진단 파일 저장 실패 ({type(write_error).__name__})', file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(
        description='v5 법률 추론 회귀 검증 val (임베딩·리랭크 및 별도 생성 서버, 사전 승인 필요)'
    )
    parser.add_argument('--output', type=Path, required=True, help='결과를 쓸 새 디렉터리 (부모 디렉터리 필요)')
    args = parser.parse_args()
    rows = load_questions()
    if [row['id'] for row in rows] != [*(f'ERR{i:03}' for i in range(1, 31)), 'CARD01', 'CARD02']:
        raise SystemExit('고정 검증셋 문항 ID와 순서를 확인하세요.')

    env, _ = evaluation_env(args.output)

    # The web app startup log includes the model server address.
    log = logging.getLogger('lawbot')
    original_level = log.level
    log.setLevel(logging.WARNING)
    stage, output = '평가 설정 확인', None
    try:
        cfg = replace(settings.load(env), embed_cache=args.output / 'embeddings')
        if cfg.profile.name != 'v5' or cfg.reranker is None or cfg.decree is None:
            raise RuntimeError('개발 설정 예시의 v5 프로필, 리랭커, 하위법령 첨부를 확인하세요.')
        stage = '실행 폴더 준비'
        with (
            QUESTIONS.open('rb') as lock,
            httpx.Client(
                base_url=cfg.model_server,
                headers={'Authorization': f'Bearer {cfg.model_token}'},
                timeout=10,
                trust_env=False,
            ) as client,
            keep_models_in_use(),
        ):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            args.output.mkdir()
            output = args.output
            stage = '실행 전 구성 확인'
            before = snapshot(cfg, client, preflight=True)
            (args.output / 'before.json').write_text(json.dumps(before, indent=2), encoding='utf-8')
            print(f'실행 전 확인 통과 · {len(rows)}문항 · 동시 1', flush=True)
            try:
                stage = '웹앱 초기화'
                REQUEST_ID.set('reasoning-val-index')
                app = service.load_app(cfg)
                stage = '질문 평가'
                with (args.output / 'answers.jsonl').open('x', encoding='utf-8') as answers:
                    summary = run_questions(app, rows, answers)
            finally:
                previous_stage, stage = stage, '실행 후 구성 확인'
                after = snapshot(cfg, client)
                (args.output / 'after.json').write_text(json.dumps(after, indent=2), encoding='utf-8')
                stage = previous_stage
    except (
        httpx.HTTPError,
        RuntimeError,
        ValueError,
        OSError,
        subprocess.CalledProcessError,
        json.JSONDecodeError,
        service.AskError,
    ) as exc:
        report_failure(
            exc.stage if isinstance(exc, service.AskError) else stage,
            exc,
            output,
            request_id=REQUEST_ID.get() if isinstance(exc, service.AskError) else None,
        )
        return 1
    finally:
        log.setLevel(original_level)
    if comparable(before) != comparable(after):
        raise SystemExit('실행 구성이 바뀌어 결과가 무효입니다.')
    if summary is None:
        raise SystemExit('요청 오류로 평가를 중단했습니다.')
    report = json.dumps(summary, ensure_ascii=False, indent=2)
    (args.output / 'summary.json').write_text(report + '\n', encoding='utf-8')
    print(report)


if __name__ == '__main__':
    raise SystemExit(main())
