# 모델 서버 고정 운영 시간 제거 검증

[PR C 계획](../plans/model-on-demand.md#pr-나누기) · [운영 절차](../operations.md#launchd-모델-사용-기반-기동정지)

## Red

기준 커밋 `0058480`에서 `uv run pytest -q --tb=line services/chatbot/tests/test_model_hours_script.py -k 'requires_a_configured_use_file or uses_only_usage_triggers'`를 실행했다. 3건이 의도대로 실패했다. 사용 파일 경로가 없거나 빈 경우 모두 기존 `apply`가 미등록 서비스를 기동했고, plist에는 정각·30분 예약이 남아 있었다.

## Green

| 명령 | 결과 |
| --- | --- |
| `uv run --no-sync pytest -q --basetemp <임시 디렉터리> --junitxml=<임시 XML> --show-capture=no --tb=no` | 기본 테스트 3,095개 통과, 기본 마커에서 10개 제외, 279.96초. 단위·계약·통합·대역 브라우저 E2E 포함 |
| `uv run --no-sync ruff check --output-format=github` · `uv run --no-sync ruff format --check` | 모두 통과. 포맷 657개 파일 확인 |
| `PYRIGHT_PYTHON_IGNORE_WARNINGS=1 uv run --no-sync pyright` 및 `services/law-calendar/src`, `services/erp-updates/src`, `services/source-hub/src` 지정 검사 | 네 범위 모두 오류·경고·정보 0건 |
| `plutil -lint -- deploy/launchd/com.lawbot.model-hours.plist.example` · `sh -n deploy/model-hours/lawbot-model-hours` | 모두 통과 |
| `uv run --no-sync pytest -q services/chatbot/tests/test_model_hours_script.py --basetemp <임시 디렉터리> --show-capture=no --tb=no` | 37개 통과, 22.38초. 전체 테스트 뒤 Ruff가 요구한 Python 예외 절 괄호 제거 후 재검증 |

가짜 launchd와 시계로 비정각의 최근 사용 기동, 3,600초 경계, 일치 상태 무변경, 정지 직전 사용 재확인, 미설정 시 미변경·오류 종료, 자동 기동 준비 한도 60초를 확인했다. 웹앱의 사용 표시·대기열·준비 대기 흐름은 기본 테스트에 포함됐다.

채팅 SPA 소스 변경 없음으로 전용 `npm` 검사는 실행 안 함. 실제 모델 E2E·모델 스모크·품질 평가도 실행 안 함. 운영 트리·환경 설정·LaunchAgents·실행 중인 서비스는 변경하지 않았다.
