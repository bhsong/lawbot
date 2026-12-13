# 계획: 답변 생성 연결을 이 맥의 로컬 서버로 한정하기

- 작성: 2026-12-12 KST. 기준 main `b6609bb`.
- 요청: README에서 외부 API 설명을 뺀 데 맞춰, 코드와 `.env.example`에서도 외부 생성 API 연결 기능을 지운다. 병합 후 제출용 zip을 다시 만들어 테스트한다.
- 배경: 외부 API는 `LAWBOT_LLM_ALLOW_EXTERNAL=1`과 https 주소로 켰다. 웹앱이 `max_tokens`, `temperature=0`, Qwen3 전용 `chat_template_kwargs`를 보내서 클라우드 추론 모델이나 엄격한 API와는 맞지 않는다. 검증한 적도 없다.

## 목표 동작

- `LAWBOT_LLM_BASE_URL`은 `http://127.0.0.1:<포트>/v1`만 허용한다. 다른 호스트는 `LAWBOT_LLM_ALLOW_EXTERNAL` 값과 관계없이 설정 오류로 시작을 거부한다.
- `LAWBOT_LLM_ALLOW_EXTERNAL`은 더 이상 읽지 않는다. 남아 있어도 무시한다(기존 `.env` 호환). 최상위 `.env`는 `LAWBOT_*`를 모두 받으므로 그대로 두고, 허용 키 목록이 있는 수집기 `.env`에서만 이 키를 "예전 설정"으로 받아들이고 무시한다.
- 시작할 때 생성 서버 `/v1/models` 확인은 항상 한다(외부라서 건너뛰는 경로 없음).

## 변경 범위

- `lawbot_common.llm_endpoint.endpoint()`: 외부 분기를 지우고 `(url, key)`만 반환한다.
- 호출부의 외부 분기 제거:
  - 웹앱: `settings`(`llm_external`), `service.load_app`, `web.py` 재기동 복구 조건, `check_deploy`.
  - 법령 변경 수집기 요약과 source-hub 메일 보강: `endpoint()` 반환 형식, 수집기의 설정 키 목록.
  - 평가 도구: `eval_v4`, `eval_reasoning`, `eval_calc_router`, `eval_m5`.
- `LawbotApp.llm_mode`와 요청 로그·피드백·평가 기록의 `mode` 값 `'api'`는 그대로 둔다(기록 형식 유지). `'external'` 값만 없어진다.
- `.env.example`의 외부 API 주석 두 줄, 수집기·source-hub README의 외부 API 문장, 모듈 docstring을 고친다.
- 테스트: 외부 API 경로를 검증하던 테스트를 지우거나 "외부 주소는 거부" 테스트로 바꾼다. 코드가 더 이상 읽지 않으므로 테스트 환경 초기화 목록에서도 `LAWBOT_LLM_ALLOW_EXTERNAL`을 뺀다. 수집기 `.env`에 이 키가 남아 있어도 읽히는지 확인하는 테스트를 더한다.

## TDD

1. Red: `ALLOW_EXTERNAL=1`이어도 https 외부 주소를 거부하고, 로컬 주소는 `(url, key)`를 반환하는 테스트. 지금은 외부 주소를 받아들이고 3개 값을 반환하므로 실패한다.
2. Green: `endpoint()`와 호출부 정리.
3. 전체 기본 테스트, ruff, pyright.

## 완료 기준

- 기본 테스트 전체(단위·계약·통합·대역 E2E)가 이 컨테이너의 기존 환경 실패 외에는 통과하고, ruff·pyright가 통과하며, CI가 통과한다.
- 저장소 코드에 `LAWBOT_LLM_ALLOW_EXTERNAL`·`llm_external`을 읽는 곳이 없다(수집기의 예전 설정 허용 목록 제외).
- 병합 후 main으로 제출용 zip을 만들어 새 폴더에서 README대로 설치·테스트하고 `docs/evals/`에 기록한다.
- 실제 모델 E2E·모델 스모크·품질 평가는 이 작업의 완료 기준이 아니며 실행하지 않는다.
