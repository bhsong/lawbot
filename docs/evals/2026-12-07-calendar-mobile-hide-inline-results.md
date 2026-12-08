# 모바일 캘린더 날짜 아래 내역 숨김 검증

[보관된 계획](../archives/calendar-mobile-hide-inline-results.md)

- 변경: 폭 700px 이하에서 `.lc-results`의 날짜 제목·건수·시행 조문·세무일정·서식 변경 목록을 CSS로 숨긴다. 불러오는 중(`role=status`)·오류(`role=alert`, 다시 시도) 안내는 남긴다. 날짜 칸을 탭하거나 Enter를 누르면 기존 날짜 내역 시트가 열린다. 데스크톱은 그대로다.
- 실행 환경: 클라우드 컨테이너(Linux). 루트 `uv sync --locked`가 torch 휠 다운로드 실패로 끝나, 캘린더 프로젝트 환경에 pytest·playwright 1.63.0(설치된 Chromium 1243과 맞는 버전)·source-hub를 임시로 더해 실행했다. CI의 playwright 1.64.1과 버전이 다르다.

## Red → Green

| 단계 | 명령 | 결과 |
| --- | --- | --- |
| Red | `pytest services/law-calendar/tests/test_calendar_ui.py -k mobile_hides` (새 테스트, 구현 전) | 실패: 390px에서 `2026년 11월 5일` 제목이 보임 |
| Green | 같은 명령 (CSS 적용 후) | 1개 통과 |

## 기존 테스트 조정

모바일 폭에서 인라인 목록에 기대던 테스트를 날짜 시트 경로로 바꿨다. 데스크톱 단언은 유지했다.

- `test_tax_schedule_is_visible_and_keyboard_accessible[320·390]`: 인라인 세무일정 영역이 없음을 확인하고, 날짜 칸에서 Enter → 시트 안 세무일정·국세청 원문 링크 확인.
- `test_date_selection_and_dialog_focus[390]`: 오늘 날짜 칸 → 시트 → 항목 → 상세 다이얼로그(포커스 순환, Before·After 세로 배치, Escape 후 시트 항목 포커스 복귀, 비교 불가 항목).
- `mobile_sheet_page`·`populated_sheet` fixture, 오래된 기록 건너뛰기 테스트 2개: 인라인 제목·영역 대신 선택된(`aria-pressed`) 날짜 칸으로 확인.
- `test_date_sheet_close_inputs_and_inline_detail_back` → `test_date_sheet_close_inputs`: 모바일 인라인 목록에서 상세를 여는 마지막 단계를 지우고 '오늘' 후 시트가 열리지 않음·날짜 선택을 확인.
- `test_preview_loading_error_and_delay_states`: 390·1280px로 확장. 모바일에서도 불러오는 중·오류 안내와 다시 시도가 보이는지 확인.

## 결과

| 층 | 명령 | 결과 |
| --- | --- | --- |
| 단위 (Vitest) | `npm run typecheck && npm test && npm run build` (`services/law-calendar/frontend`) | typecheck 통과, 64개 통과, 빌드 통과 |
| 대역 E2E | `pytest services/law-calendar/tests/test_calendar_ui.py` | 34개 통과 |
| 단위·통합·대역 E2E | `pytest services/law-calendar/tests packages/lawbot-common/tests` | 357개 통과, 3개 실패. 실패 3개(`test_common_envfile.py`)는 `law_monitor` 미설치로 인한 환경 문제이며 변경 전 코드에서도 같게 실패 |
| 린트 | `ruff check`, `ruff format --check` (변경한 테스트 파일) | 통과 |
| 저장소 전체 기본 테스트 | CI `uv run pytest` (커밋 `4364968`, [실행 기록](https://github.com/bhsong/lawbot/actions/runs/47845797435)) | 3,115개 통과, 10개 선택 제외, 345.82초. 같은 CI에서 ruff·pyright·캘린더 typecheck·Vitest 64개·build 통과. 로컬 컨테이너에서는 루트 의존성 설치 실패로 실행 못 함 |
| 실제 모델 E2E·모델 스모크·평가 | — | 실행 안 함(모델 호출 없는 변경) |
