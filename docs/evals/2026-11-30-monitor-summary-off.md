# monitor 모델 요약 끄기 검증 (2026-11-30)

[PR A 계획](../archives/model-on-demand.md#monitor-요약-끄기) · [운영 문서](../operations.md#launchd-모델-사용-기반-기동정지)

`LAW_MONITOR_SUMMARY=off`는 monitor 요약 단계의 생성 서버 사용만 끈다. 조문이 바뀐 날 기본 점검(`lawbot-articles-update --restart`)은 생성 URL·키를 검증하고 웹앱을 재시작한다. 웹앱은 시작할 때 생성 서버 준비를 기다린다.

## Red

`uv run pytest -q services/monitor/tests/test_mon_summary.py -k 'summary_off or reenabled or invalid_summary_setting' --tb=short` — 8건 실패, 24건 제외. `off` 2건은 금지한 생성 설정을 읽었고, 잘못된 설정 6건은 종료 코드 2 대신 0을 반환했다.

리뷰 수정 전: `LAWBOT_ENV_FILE= uv run --locked --no-env-file pytest -q services/monitor/tests/test_mon_summary.py services/source-hub/tests/test_digest.py -k 'managed_daily_with_summary_off or summary_off_markdown or summary_off_events_dir or invalid_summary_setting or form_list_limit or previous_model_text' --tb=short --show-capture=no` — 3건 실패, 10건 통과, 44건 제외. 관리 JSON을 교체하지 못해도 종료 코드가 0이었고, digest가 이전 모델 문구를 읽었으며, `off` 보고서에서 16번째 서식을 생략했다.

이후 digest 해시 검증과 이에 의존하던 테스트는 PR A 범위에서 제외했다. `digest.py`와 `test_digest.py`는 `main`과 바이트 단위로 일치한다.

## 검증 명령

| 명령 | 결과 |
| --- | --- |
| `LAWBOT_ENV_FILE= uv run --locked --no-env-file pytest -q --tb=no --show-capture=no -r N --junitxml="$scratch/pytest-report.xml" -o junit_family=xunit1` | 3,081개 통과, 1개 실패, 10개 선택 제외, 건너뜀·오류 없음 (301.07초) |
| `uv run --locked --no-env-file ruff check --output-format=github` | 통과 |
| `uv run --locked --no-env-file ruff format --check` | 648개 파일 포맷 일치 |
| `PYRIGHT_PYTHON_IGNORE_WARNINGS=1 uv run --locked --no-env-file pyright` | 오류·경고·정보 각 0건 |
| 위 Pyright 명령에 `services/law-calendar/src`, `services/erp-updates/src`, `services/source-hub/src`를 각각 지정 | 세 검사 모두 오류·경고·정보 각 0건 |

가짜 수집·점검으로 검증했다. `off` 요약은 생성 URL 없이 `calls=0`으로 끝나고, Markdown에 점검 결과와 16번째 서식을 포함한 모든 하위 서식의 이름·원문 경로를 남긴다. `on`의 15개 표시 한도와 관리형 JSON·실행 행 형식은 그대로다. `off`에서 관리 JSON 교체 실패는 종료 코드 1을 반환하고 이벤트를 대기로 남긴다. Markdown 쓰기 실패도 대기 상태를 유지한다. `--events-dir`는 DB 행을 변경하지 않았고 생성 호출도 없었다. 잘못된 설정의 `daily`는 수집·점검 결과를 stdout에 남긴 뒤, 요약 실행을 만들지 않고 stderr에 설정 키를 출력하며 종료 코드 2를 반환했다.

## 기본 테스트 실패와 재검증

리뷰 반영 시점의 유일한 실패는 월말에만 깨지는 기존 캘린더 테스트 `services/law-calendar/tests/test_calendar_ui.py::test_desktop_date_click_keeps_inline_results_without_random_uuid`였다(Playwright `Locator.click: Timeout 30000ms exceeded`). 이번 변경과 관계없으며 PR #216(`8254ac1`)에서 테스트 시계를 고정해 고쳤다.

PR #216을 병합한 main을 이 브랜치에 합친 뒤(2026-11-30 KST) 다시 실행했다.

| 명령 | 결과 |
| --- | --- |
| `uv run --locked --no-env-file pytest -q -p no:cacheprovider` | 3,082개 통과, 10개 선택 제외, 실패 없음 (428.84초) |
| `uv run ruff check --output-format=github` / `uv run ruff format --check` | 통과 (650개 파일) |
| `uv run pyright`, `uv run pyright services/{law-calendar,erp-updates,source-hub}/src` | 모두 종료 코드 0 |
