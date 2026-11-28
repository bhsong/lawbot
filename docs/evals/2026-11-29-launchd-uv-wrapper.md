# launchd uv 래퍼 검증 (2026-11-29)

[구현 계획](../archives/launchd-uv-wrapper.md) · [운영 설치 절차](../operations.md#상시-운영과-개발-동시-실행)

- Red: `LAWBOT_ENV_FILE= uv run --locked --no-env-file pytest -q --tb=short --show-capture=no services/chatbot/tests/test_launchd_uv_wrapper.py`에서 7건 실패. 웹·모델 서버·모니터 plist는 첫 인자로 uv를 직접 가리켰고, 래퍼 파일이 없어 실행 및 권한 확인이 실패했다.
- Green: 세 plist의 첫 인자와 `LAWBOT_UV`, 기존 uv 인자 목록을 확인했다. 래퍼 실행 권한, 공백과 빈 문자열을 포함한 인자 전달, PID와 종료 코드 유지, `LAWBOT_UV` 미설정·빈 값에서 uv를 실행하지 않고 stderr로 오류를 알리는 동작을 확인했다.

| 명령 | 결과 |
| --- | --- |
| `LAWBOT_ENV_FILE= uv run --locked --no-env-file pytest -q --tb=no --show-capture=no -o console_output_style=count -r N` | 3,065개 통과, 기본 실행 대상 외 10개 제외 (307.82초). 단위·계약·통합·대역 E2E 포함 |
| `uv run --locked --no-env-file ruff check --output-format=github` | 통과 |
| `uv run --locked --no-env-file ruff format --check` | 643개 파일 포맷 일치 |
| `PYRIGHT_PYTHON_IGNORE_WARNINGS=1 uv run --locked --no-env-file pyright` | 오류·경고·정보 각 0건 |
| `uv run --locked --no-env-file pyright <경로>` (`services/law-calendar/src`, `services/erp-updates/src`, `services/source-hub/src` 각각) | 세 검사 모두 오류·경고·정보 각 0건 |

운영 반영 및 실제 launchd 확인, 실제 모델 E2E, 모델 스모크, 품질 평가: 실행 안 함.

## 리뷰 반영

[리뷰 반영 계획](../archives/launchd-uv-wrapper-review.md)

- Red: `LAWBOT_ENV_FILE= uv run --locked --no-env-file pytest -q --tb=short --show-capture=no services/chatbot/tests/test_launchd_uv_wrapper.py`에서 4건 실패, 7건 통과. `uv`와 `./uv`는 가짜 uv를 실행해 37로 끝났고, 디렉터리와 실행 권한 없는 파일은 셸의 실행 오류로 126을 반환했다.
- Green: `/`로 시작하는 실행 가능 일반 파일만 허용한다. 잘못된 값은 가짜 uv를 실행하지 않고 stderr로 알린 뒤 1을 반환한다. `PATH`에 uv가 없는 성공 경로에서 인자·PID·종료 코드 유지도 확인했다.
- 문서: 쓰기 권한의 신뢰 조건과 계정 추가 시 재확인, 래퍼 도입 전 커밋으로 롤백할 때 plist 세 개 복원·재등록과 백업 보존을 명시했다. 두 문서의 LWCR 예제는 zsh에서 `launchctl` 대역으로 미등록·표시 있음·표시 없음 분기를 각각 확인했다.

| 명령 | 결과 |
| --- | --- |
| `LAWBOT_ENV_FILE= uv run --locked --no-env-file pytest -q --tb=no --show-capture=no -o console_output_style=count -r N` | 3,069개 통과, 기본 실행 대상 외 10개 제외 (270.64초). 단위·계약·통합·대역 E2E 포함 |
| `uv run --locked --no-env-file ruff check --output-format=github` | 통과 |
| `uv run --locked --no-env-file ruff format --check` | 645개 파일 포맷 일치 |
| `PYRIGHT_PYTHON_IGNORE_WARNINGS=1 uv run --locked --no-env-file pyright` | 오류·경고·정보 각 0건 |
| `uv run --locked --no-env-file pyright <경로>` (`services/law-calendar/src`, `services/erp-updates/src`, `services/source-hub/src` 각각) | 세 검사 모두 오류·경고·정보 각 0건 |

운영 반영 및 실제 launchd 확인, 실제 모델 E2E, 모델 스모크, 품질 평가: 실행 안 함.
