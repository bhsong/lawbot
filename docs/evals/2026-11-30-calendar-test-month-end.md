# 캘린더 화면 테스트 월말 실패 검증

[보관된 계획](../archives/calendar-test-month-end.md)

대상: `services/law-calendar/tests/test_calendar_ui.py::test_desktop_date_click_keeps_inline_results_without_random_uuid`.

## Red

테스트 파일을 변경하지 않고 저장소 밖 임시 pytest 플러그인으로 Chromium 시계를 2026-11-30 UTC 자정에 맞췄다. `ArrowRight`로 다음 달이 열린 뒤 `day.click()`이 `2026년 11월 30일, 시행 4건` 버튼을 30초 동안 찾지 못했다. `uv run --no-sync pytest -p calendar_wall_clock --tb=short <대상>` 결과: 1개 실패.

## Green

대상 테스트에서 페이지를 열기 전에 `clock.install()`로 2026-11-15 UTC 자정을 지정했다. 데모는 브라우저의 KST 오늘에 예시 조문 4건을 배치한다. 고정한 날짜에서 `ArrowRight`를 눌러도 같은 달이므로 원래 날짜를 다시 클릭해 인라인 결과를 확인할 수 있다. 기존 단언은 유지했다.

레포 밖 플러그인으로 날짜를 주입한 뒤 `uv run --no-sync pytest -p calendar_wall_clock -q`에 대상과 `test_date_selection_and_dialog_focus`(화면 폭 2종), `test_preview_loading_error_and_delay_states`를 지정했다. 대상은 페이지 로드 후에도 브라우저 시계가 11월 15일임을 확인했다. 같은 데모를 쓰는 나머지 3개 케이스는 주입한 날짜 그대로 통과해 수정하지 않았다.

| 주입한 날짜 | 고정한 대상 | 변경하지 않은 대조 케이스 |
| --- | --- | --- |
| 2026-11-30 | 통과 | 3개 통과 |
| 2026-12-31 | 통과 | 3개 통과 |
| 2026-12-01 | 통과 | 3개 통과 |
| 2026-11-15 | 통과 | 3개 통과 |

## 기본 테스트와 정적 검사

| 명령 | 결과 |
| --- | --- |
| `uv run --no-sync pytest --basetemp <임시 경로> --junitxml=<임시 XML> --durations=10` | 3,069개 통과, 10개 선택 제외, 269.27초. 단위·계약·통합·대역 E2E 포함 |
| `uv run --no-sync ruff check --output-format=github` | 통과 |
| `uv run --no-sync ruff format --check` | 647개 파일 통과 |
| `uv run --no-sync pyright` 및 `services/law-calendar/src`, `services/erp-updates/src`, `services/source-hub/src` 지정 검사 | 4개 범위 모두 오류·진단 경고 0건 |

첫 전체 실행은 실패 표시 없이 86%까지 진행했으나 실행 제한 240초에 걸렸다. CI와 같은 20분 한도로 다시 실행해 전체 통과를 확인했다.

실제 모델 E2E, 모델 스모크, 품질 평가는 실행하지 않았다. 캘린더 앱 코드, 데모 데이터, 다른 서비스, 운영 트리와 운영 설정은 변경하지 않았다.
