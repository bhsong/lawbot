# 모델 서버 고정 운영 시간 제거 검증

[PR C 계획](../archives/model-on-demand.md#pr-나누기) · [운영 절차](../operations.md#launchd-모델-사용-기반-기동정지)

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

## PR C 리뷰 보완

- 운영 절차: 앱의 `.env` 로더로 읽은 마커 경로를 임시 plist의 `WatchPaths`와 대조하고, 경로 환경변수를 주입하지 않은 `lawbot.model_hours`가 판정하는지 확인한다. 임시 plist 검사와 기존 plist 백업을 마친 뒤에만 예약을 교체한다. 첫 `apply`의 종료 코드 0을 확인한 뒤 웹앱을 재시작하며, 등록이나 첫 실행 실패 시 백업을 복원하고 다시 등록한다.
- 모델 plist는 `~/Library/LaunchAgents/`에 유지한다. 로그인 시 로드와 웹앱의 시작 표시로 기동하고, 마지막 기록에서 60–65분 뒤 정지하는 것이 정상이다. 운영 문서의 수동 배포 점검 7곳은 모두 `check_deploy --wake`를 사용한다. 예약 내부 probe만 깨우지 않는다.
- 회귀 Red: `0058480`의 셸·Python 소스를 임시 디렉터리에 펼치고 새 테스트 두 파일을 `-k legacy_model_hours`로 실행했다. 운영 시간 밖인 03:00에 기존 코드는 최근 마커가 있어도 서버를 기동하지 않았고, 웹 질문을 `off_hours`로 거절했으며, 같은 설정에서 마커 경로만 빼면 종료 코드 0을 반환했다. 세 경로 모두 의도대로 실패했다.
- 첫 Green 시도는 웹 완료 이벤트가 표제를 제거하는 기존 화면 계약을 단언에 반영하지 않아 1건 실패했다. 단언만 수정했으며, 아래는 마지막 변경 뒤 다시 실행한 결과다.

| 명령 | 최종 결과 |
| --- | --- |
| `uv run --no-sync --no-env-file pytest -q --basetemp <임시 디렉터리> --junitxml=<임시 XML> --show-capture=no --tb=no` | 기본 테스트 3,097개 통과, 기본 마커에서 10개 제외, 251.89초. 단위·계약·통합·대역 브라우저 E2E 포함 |
| `uv run --no-sync --no-env-file ruff check --output-format=github` · `uv run --no-sync --no-env-file ruff format --check` | 모두 통과. 포맷 658개 파일 확인 |
| `PYRIGHT_PYTHON_IGNORE_WARNINGS=1 uv run --no-sync --no-env-file pyright` 및 `services/law-calendar/src`, `services/erp-updates/src`, `services/source-hub/src` 지정 검사 | 네 범위 모두 오류·경고·정보 0건 |
| `plutil -lint -- deploy/launchd/com.lawbot.model-hours.plist.example` · `sh -n deploy/model-hours/lawbot-model-hours` | 모두 통과 |
| 운영 문서 설치·교체 블록 `zsh -n` 및 임시 홈에서 가짜 `launchctl`로 실행 | 모두 통과. 경로 불일치 시 무변경, 첫 정상 종료 확인 뒤에만 재시작, 등록·첫 실행 실패 시 각각 백업 복원 및 재등록 확인 |

실제 모델 E2E·모델 스모크·품질 평가: 실행 안 함. 운영 트리, 운영·개발 `.env`, 실제 LaunchAgents 및 실행 중인 서비스는 변경하지 않았다.
