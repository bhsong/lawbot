# Lawbot 법령 변경 캘린더: Phase 0 조사 및 Phase 1 계획

## 2026-12-03 공개 화면 정리 및 서식 감지 확인

최신 main `620c922`에서 새 브랜치 `fix/calendar-layout-and-news`를 만들었다. 사용자 후속 요청에 따라 서식 감지 확인에서 간이세액표·신고 서식의 날짜별 목록 연결까지 같은 PR에서 구현한다. 실제 모델 호출·외부 수집·운영 배포·PR 병합은 하지 않는다. 다른 미완료 계획서와 실습 가이드는 이동하거나 수정하지 않는다.

- 공개 화면 header의 보류 버튼은 `.lc-more`의 자동 좌우 margin 때문에 가운데로 밀린다. header 전용 margin으로 달력과 동일한 오른쪽 경계에 맞추며 모바일과 dialog 동작도 유지한다.
- 수집/검증 시각·KST 기준과 국세청 세무일정 확인/갱신 상태 안내를 하단 footer로 옮긴다. 달력·세무일정 내용과 조회 계약은 유지한다.
- 공개 달력의 키보드 안내 문구만 시각적으로 숨긴다. 공통 MonthCalendar 코드와 챗봇은 바꾸지 않고 기존 방향키/Home/End/Page Up/Down 동작 및 grid 설명 연결을 유지한다.
- ERP 자료 탭의 진입만 제거하고 ERP 화면 모듈·단위 검사·수집기·설정·API·정적 내보내기와 저장 데이터는 보존한다. 기존 #erp 링크는 법령 캘린더로 정규화한다. 단일 법령 캘린더 탭을 유지하며 ERP 전용 데이터를 페이지 진입 때 조회하지 않는다.
- 기존 AgencyNews를 법령 캘린더에 렌더링해 국가법령정보센터·고용노동부·재정경제부·국세청 등 기관 패널의 우측 고정 위치와 hover/키보드/터치 동작을 유지한다. 수집원이나 수집 방법을 바꾸지 않는다.
- 기존 monitor `lawgo_forms` 등록 이벤트를 읽는 어댑터를 추가한다. 기존 06:30 수집 뒤 sync 점검에서 조문과 함께 가져오되 새 수집원·수집 방법·범위는 추가하지 않는다. 최근 `legalize_law` 수집 성공·등록 JSON 일치·원문 텍스트 해시·공식 출처를 검증하고 재실행 중복과 실패 기록을 관리한다.
- 사용자 추가 결정으로 모든 서식 변경은 KST 감지일과 `dateBasis=detected`로 배치한다. 서식에 직접 매핑된 `dates.effective_dates`의 단일 날짜는 참고 정보 `effectiveOn`으로만 제공하고 부모 법령에서 상속된 `dates.effective`는 사용하지 않는다. 날짜가 없거나 복수이면 `effectiveOn=null`과 시행일 미확인을 명시한다. 이는 법적 효력 승인과 별개의 변경 감지 알림이다. 삭제 이벤트는 종전 원문 링크로 구분한다.
- DB v10은 `form_changes` 테이블·날짜 색인만 추가하고 기존 조문·검토 이력·ERP 데이터는 보존한다. v9→v10 명시적 migration 전에 백업한다. API `GET /api/form-changes?month=YYYY-MM` → `PublicFormChanges.items`와 같은 월의 `/data/form-changes/YYYY-MM.json`을 추가하고 월 색인에 서식 날짜를 포함한다. Python→TypeScript 타입을 생성한다. 공개 전용 달력·날짜 목록·모바일 sheet에 별도 서식 표시를 추가하고 공통 UI/챗봇 코드는 유지한다.
- 기존 수집 범위는 소득세법 시행령의 별표, 소득세법 시행규칙의 별표·서식, 조세특례제한법 시행규칙의 서식이다. 기존 정상 수집으로 저장된 변경과 이후 변경을 연결하며 최초 수집의 전체 서식 목록이나 모든 국세청 독립 서식의 과거 이력을 소급 생성하지 않는다. 원문 텍스트가 같은 PDF의 모양·바이트 변경은 감지 범위에 포함된다고 단정하지 않는다.

검증: App의 ERP 탭/legacy 링크와 불필요한 ERP 요청 제거, 하단 상태 정보와 기관 버튼, 데스크톱 버튼/달력 우측 좌표 일치, 키보드 도움말 비노출·탐색 유지, 모바일 폭/소식 패널/날짜 dialog 회귀, ERP export/수집 회귀를 검사한다. 제거된 공개 ERP UI 흐름은 캘린더 진입·보존된 정적 ERP 데이터·이동된 소식 동작 검사로 대체하고 ERP 컴포넌트 단위 검사는 유지한다. 두 frontend 검사·빌드와 전체 기본 pytest·lint/type/lock/schema를 실행한 뒤 커밋·일반 PR을 만들고 CI를 확인한다. 상세 실측과 서식 확인 근거는 docs/evals에 기록하고 README에는 최종 사용법만 반영한다.

| 단계 | 작업 브랜치/커밋 | 주요 변경 파일 | 테스트 명령 | 결과 | 미해결 |
|---|---|---|---|---|---|
| 공개 화면·서식 감지일 연결 | fix/calendar-layout-and-news / 이 기록과 같은 커밋 | law-calendar의 UI·forms/sync·DB v10·API/export/타입·검사, PLAN/evals·사용법 | 기본 pytest 전체, 두 frontend typecheck/test/build, Ruff/Pyright/compileall/schema/lock | Python 3,116개·캘린더 Vitest 58개·챗봇 56개 및 품질 검사 통과; 320/390/768/1440px 회귀·합성 렌더 확인 | macOS PR CI 별도 확인, 실제 운영 수집/실기기/모델/배포 미실행; 운영 반영 시 v10 migration 필요 |

실측·초기 실패와 Linux 실행 환경 보완은 [검증 기록](../evals/2026-12-03-calendar-forms-and-layout.md)에 남겼다. 챗봇·공통 UI·모니터/ERP/Source Hub 수집기 코드는 수정하지 않았다.

## 보류 항목의 시행 범위와 부칙 근거 (2026-11-06)

- 시행일 조항과 별도 적용례·경과조치·타법개정 조항을 분리한다. 저장 원문의 타법개정 부칙은 공포번호·공포일·대상 법령·조문이 일치할 때만 사용한다.
- 항·호에만 적용되는 시행일은 저장 원문의 해당 범위에 연결한다. 날짜가 다른 변경은 같은 조문이라도 일정 행을 나눈다. 해석 또는 원문 매핑이 불확실한 자료는 보류하고 저장 원문의 법적 효력 비교 상태는 유지한다.
- 캘린더 코드와 개발 DB 사본에서만 작업한다. 보류 16건과 기존 자동 공개 항목, 동일 원천 재입력, 수동 검토 이력, API·브라우저의 범위별 원문 표시를 검증한다.

## 캘린더 기본 시행일과 저장 원문 비교 (2026-11-05)

- 부칙의 기본 시행일과 예외를 모두 읽은 경우에만 예외 대상이 아닌 조문에 기본 날짜를 적용한다. 해석이 불완전한 범위, 항·호 일부, 상충 근거는 보류한다. 근로기준법 제109조는 2026-10-08, 제101조·제102조는 2026-12-08을 확인한다.
- 공개 상세에서 저장된 신·구 원문을 나란히 보여 주고 법적 효력 검증 상태를 별도로 표시한다. 기존 법적 비교와 국회 일정의 화면 계약은 유지한다.
- 캘린더 테스트와 기존 5건의 개발 DB 사본으로 재입력, 달력 날짜 및 Chromium 상세를 확인한다. 수집기와 운영 환경은 범위 밖이다.

## 캘린더 조문 변경·시행일 판정 보완 (2026-11-05)

- 캘린더 import에서 조문별 신·구 원문을 직접 대조한다. 제100조의2처럼 본문과 제목이 같은 조문은 보류·공개 후보에서 제외한다.
- 부칙의 시행일 조항에서 조문 전체를 명시한 예외 날짜를 판정한다. 근로기준법 제21533호의 제101조·제102조는 2026-12-08로 표시하고, 제102조 신판의 삭제 표식은 원문 그대로 보존하면서 요약에 삭제를 표시한다. 해석할 수 없는 범위·항호 일부·상충 근거는 보류한다.
- 동일한 원천으로 재판정할 때 자동 처리만 갱신하고 수동 승인·반려·철회 이력을 보존한다. 임시 DB와 개발 미리보기 DB 사본에서 재입력·날짜 집계·브라우저 상세를 확인한다. 수집기·운영 DB·운영 서비스 변경은 범위 밖이다.

## 06:30 모니터링과 캘린더 import 연결 (2026-11-05 사용자 지시)

사용자가 import도 기존 06:30 모니터링 작업에서 실행하도록 지정했다. 새 브랜치 `codex/law-calendar-daily-import-20261105`는 미병합 PR #71 head `e33aaa5`를 기반으로 한다. 변경 이유와 실행 순서를 이 계획에 기록하며 PR 병합·운영 launchd 등록/실행·실제 외부 수집·모델 호출은 하지 않는다.

- 기존 daily의 수집→점검→요약 순서를 유지하고 첫 점검에 캘린더 import를 추가한다. 별도 06:30 병렬 작업을 등록하지 않아 수집 완료와 경쟁하지 않는다. 기존 모니터링 잠금과 점검의 실패 격리·요약 기록을 재사용한다.
- 모니터링과 캘린더는 별도 프로세스·의존성·DB를 유지한다. monitor는 calendar를 import하지 않는다. generic checks에 `{uv}`/`{root}` 자리표시를 추가하고 독립 calendar 프로젝트의 `python -m law_calendar.sync`를 호출한다. uv는 launchd 템플릿의 명시적 절대 경로를 사용한다. calendar의 환경은 배포 시 사전 sync하고 스케줄에서는 --no-sync로 실행한다.
- sync는 monitor state.db를 읽기 전용으로 열어 최신 normal 수집에서 legalize_law가 정상 완료됐는지 확인한다. state.events에 등록된 법령 JSON만 가져와 replay·행정규칙·서식·미커밋 파일을 배제한다. 모델 요약의 processed_at과 독립적으로 미등록 이벤트를 가져오고 이전 실패를 재시도한다. 2026-11-10 사용자 결정으로 캘린더에 기록된 event_id는 JSON을 열기 전에 건너뛴다. 원천 DB·파일에는 쓰지 않는다.
- 날짜 자동 처리·보류는 기존 import를 재사용한다. 정상 수집과 import가 모두 성공하면 변경 0건인 날에도 원천 정상 수집 완료 시각을 calendar 상태에 기록한다. 실패하면 신선도를 갱신하지 않고 점검 실패 종료 코드 2와 실행 기록을 남긴다. 기존 챗봇 점검·요약은 이어서 실행한다.
- calendar DB 경로는 LAW_CALENDAR_DB로 명시하고 운영 DB를 자동 생성/마이그레이션하지 않는다. launchd 템플릿에 uv·DB 설정을 추가하되 시간은 Mac KST 06:30 그대로 유지한다. 실제 경로 입력·의존성 준비·등록은 추후 운영 반영 때 수행한다.
- 입법예고 실수집·입력은 여전히 없다. 합성 개발 예시를 제외하면 공개 왼쪽 패널은 0건/빈 상태이며, 이번 작업은 입법예고 데이터를 만들거나 채우지 않는다.

검증: 임시 monitor DB/파일→sync→calendar DB/API, 모델 요약 완료 여부와 무관한 입력, 재실행 중복 방지, 실패·수집 0건·누락 DB·경로/원천 불일치·등록되지 않은/replay 이벤트 제외, 06:30 plist와 점검 순서·종료 코드·뒤 점검 유지, 전체 기본 회귀 및 기존 UI/타입/빌드 검사를 실행한다. 기존 파일 수정은 모니터링 generic checks/설정/배포 템플릿과 사용법·검증/계획에 한정하고 챗봇·모델 서버는 변경하지 않는다.

## 자동 처리 및 보류 목록 계약 (2026-11-05 사용자 승인)

사용자가 건별 수동 승인 대신 확실한 항목 자동 처리·모호한 항목 보류·표본 확인으로 운영 정책을 변경했다. PR #70의 수동 승인 기본값은 아래 범위에서 대체한다. #70이 아직 열려 있어 그 head `b534c31`에서 새 브랜치 `codex/law-calendar-auto-holds-20261105`를 만들며 후속 PR은 #70 브랜치를 대상으로 차이만 담는다. #70 병합·운영 배포·외부 수집·실제 모델 호출은 하지 않는다.

- 저장된 monitor 입력을 가져올 때 순수 규칙으로 시행일을 판정한다. 공식 출처 링크, 유효한 공포일, 단순하고 명시적인 최신 부칙의 시행일 또는 조문 전체를 지칭하는 시행 메타데이터 등 판정 근거가 있는 경우 날짜를 자동 확인한다. 기본 시행일만 있거나 위임 표현·복잡한 부칙·항/호 일부 시행·상충 날짜는 보류한다. 지원하지 않는 표현은 추측하지 않는다.
- 날짜가 자동 확인되면 원문과 별도의 규칙 기반 요약을 만들어 공개한다. 이 과정은 Git 구판·신판의 법적 효력 비교까지 검증하지 않으므로 comparable=false를 유지하고 화면에 비교 미확인을 표시한다. 원문 버전·자동 판정 근거와 규칙 버전을 감사 기록으로 남긴다. 명시적으로 반려·철회한 항목을 재입력만으로 자동 게시하지 않는다.
- DB v3에 snapshot과 연결된 보류 사유를 추가한다. 공개 보류는 자동 판정기가 등록한 현재 snapshot의 검토 대기 조문으로 제한한다. 일반 미승인 데이터·원문·내부 오류·로컬 경로를 노출하지 않는다. 반려·철회·승인·과거 snapshot은 목록에서 제외한다.
- GET /api/law-holds?page=1&page_size=20을 추가한다. 법령명·조문·보류 사유·공식 출처·수집 시각만 반환하는 읽기 전용 페이지 응답이며 달력 날짜나 건수에 섞지 않는다. TypeScript 계약 생성도 갱신한다.
- 화면 상단에 '보류 목록' 버튼을 두고 누르면 전체 날짜에 걸친 목록을 dialog로 표시한다. 로딩·0건·오류/재시도·페이지 이동·모바일·키보드 닫기와 포커스 복귀를 지원한다. 개발 예시에만 명시적인 합성 보류 항목을 추가하고 production에 포함하지 않는다.
- 2026-11-10 사용자 결정으로 보류 대화상자의 읽기 전용 계약을 변경한다. 관리자 웹앱에서 시행일 보류를 승인하고 국회 보류를 승인·반려·철회할 수 있다. 쓰기는 서비스 토큰으로 보호하고 CLI와 같은 검토 검증을 적용한다. 공개 보류 API는 읽기 전용으로 제공한다. [변경 계획](../archives/calendar-hold-approval.md)

TDD로 확정/위임/복잡/누락/상충/부분 시행, 자동 공개와 보류 분리, 거절·철회 및 snapshot 상태, API 페이지·입력·정보 제한, dialog 빈/실패/페이지/모바일/키보드 흐름을 검증한다. 전체 기본 회귀·두 frontend·lint/type/build·lock/schema 검사 후 PR CI를 확인한다. 진행과 한계는 PLAN/evals에 기록하고 README에는 사용법만 반영한다.

## Phase 3 작업 계약 (2026-11-05)

PR #69 병합 main `a59ea74`에서 새 브랜치 `codex/law-calendar-phase3-20261105`를 만들었다. 이번 요청은 다음 단계 구현을 허용하며 PR 병합·운영 반영·실제 모델 호출은 허용하지 않는다.

- 기존 monitor 코드·DB·수집 스케줄을 바꾸지 않는다. 캘린더 전용 오프라인 어댑터가 monitor의 `legalize_law` 이벤트 JSON과 `old/new.file` 사본을 읽는다. 경로는 명시한 monitor home 내부로 제한한다. 수집·daily·LLM 명령을 실행하지 않는다.
- SQLite v2 순방향 마이그레이션에 원천 snapshot, 법령/조문 원문 버전, 변경-버전 연결, import 실행 기록을 추가한다. v1 DB를 백업한 뒤 적용하며 기존 공개 데이터와 API 계약은 유지한다. 동일 원천/이벤트·내용 재입력은 무변경, 정정된 내용은 새 snapshot을 남기고 해당 이벤트·조문을 검토 대기로 되돌린다.
- 원천의 변경 조문 목록으로 저장된 원문을 추출한다. before/after는 원문 그대로 저장하고 요약은 별도 규칙 기반 검토 초안만 만든다. 원천의 기본 시행일·공포일·감지일로 공개 시행일을 자동 결정하지 않는다. 부칙·원천 날짜·조문시행 메타데이터는 검토 자료로 보존한다.
- CLI `import/list/show/review`를 제공한다. 승인 입력에는 현재 snapshot 식별자, 공식 출처, 조문별 시행일·근거 URL·별도 요약, 비교 및 날짜/부칙 검증 표시가 필요하다. 승인/반려/철회와 재입력 시 승인 해제를 트랜잭션과 감사 이력으로 기록한다. 공개 서버에 쓰기 경로를 추가하지 않는다.
- 공개 대상은 관리자가 실제 검토하여 승인한 법령·조문으로 제한한다. 미지원 행정규칙·서식·실패 이벤트는 실행 기록에 남기고 공개 후보로 변환하지 않는다. 기존 입법예고 수집기·인증·실제 응답은 없으므로 예고 수집을 구현했다고 표시하지 않는다. 라이브 원천 연동·효력 구간 자동 검증은 후속 작업으로 남긴다.
- TDD로 재입력/정정/신설·삭제/미확정일/오류 격리/경로 탈출/승인 전 비노출/승인·철회 공개 일관성/오래된 검토 거절/마이그레이션 보존을 확인한다. 합성 monitor 파일→CLI→DB→독립 API→브라우저 흐름을 검증하고 전체 기본 회귀와 lint/type/build를 실행한다. 실제 법령 1건의 법적 정확성 검증·외부 수집·배포는 실행하지 않는다.

변경은 `services/law-calendar`와 이 계획·검증 기록에 한정한다. README에는 CLI 사용법만 추가한다. 다른 세션 계획서는 미완료 항목이 남아 있어 이동·수정하지 않는다.

## Phase 2 작업 계약 (2026-11-05)

PR #68 병합 main 9a54fc3에서 `codex/law-calendar-phase2-20261105`를 생성했다. 독립 Python 패키지 law_calendar를 services/law-calendar에 추가한다. 수집·LLM·챗봇 패키지를 import하지 않는다. 별도 SQLite DB를 명시적으로 초기화하고 조회 서버는 read-only로 연다. 운영 DB를 자동 생성하거나 예시 데이터를 자동 삽입하지 않는다.

스키마 v1: laws, change_events, article_changes, review_audit, collection_status. 이벤트와 조문 변경은 1:N, 각각 pending/approved/rejected/withdrawn 상태이며 두 레벨 모두 승인·검증되고 공식 HTTPS 출처가 있는 건만 공개한다. published_on/promulgated_on/effective_on/comment_deadline/collected_at/verified_at을 분리한다. raw before/after와 summary는 별도 열이며 diff는 응답에서 계산한다. 원문 버전·snapshot 수집 모델은 Phase 3에서 추가 마이그레이션한다.

API: /api/law-calendar?month=YYYY-MM, /api/law-events?date=YYYY-MM-DD&type=all|notice|effective&page=1&page_size=100, /api/law-changes/{id}, /api/law-calendar/status. UI의 월 공급자 호환을 위해 law-events는 month 필터도 지원한다(date와 배타적). 목록은 공개된 조문 변경 행이며 notice_count는 예고 문서 수, effective_count는 시행 조문 변경 수다. 응답은 KST 일자, 날짜별 집계, 페이지 정보, 공개 검증 상태·출처를 포함한다. 월 목록에는 화면 비교용 원문도 제공하며 상세 endpoint와 같은 공개 조건을 사용한다.

개발 예시는 기존 개발 모드에만 유지한다. production은 same-origin API를 credentials:omit으로 읽고, 데이터 미연결/오류를 공개 항목 0건과 구분한다. 큰 월 목록은 페이지를 순차로 조회하고 취소·실패 시 불완전 월을 표시하지 않는다. 샘플은 pytest 임시 DB에서만 사용한다. 마이그레이션은 user_version과 순방향 SQL로 관리하고, 기존 DB에는 backup API로 사본을 만든 뒤 적용한다.

검증: 대기/반려/철회·검증 시각/출처 미확인 비노출, 집계/목록/상세 일치, 날짜·유형·페이지 검증, 다조문·조문별 시행일, 원문/diff 보존, DB 부재 503, frontend 취소·페이지·오류 처리, DB→독립 서버→브라우저. 실제 데이터 수집과 승인 CLI/UI는 Phase 3이며 이번 단계는 공개 쓰기 endpoint를 만들지 않는다. README에는 사용법만, 과정·계약 변경은 이 계획과 검증 기록에 남긴다.

## 변경된 배포·서비스 경계 (2026-11-05 사용자 지시)

캘린더는 챗봇과 다른 서브도메인의 루트 `/`에서 로그인 없이 제공하는 독립 앱이다. 아래 실사 당시의 같은 사이트 `/law-calendar` 가정과 chatbot 패키지 통합 제안은 이 지시로 대체한다. 챗봇은 Mac mini 모델 서버를 사용하는 비공개 로그인 서비스로 유지한다.

- UI·package.json·lock·Vite 설정·빌드 출력은 `services/law-calendar/frontend`로 이동하고 독립한다. 다른 서비스 소스나 챗봇 CSS를 import하지 않는다.
- 챗봇의 main/App/인증 경로는 캘린더 추가 전 상태로 되돌린다. 캘린더에 챗봇 링크나 세션 확인을 넣지 않는다.
- Phase 1 배포 산출물은 독립 정적 `dist/`다. 챗봇 서버·모델 서버·monitor가 꺼져 있어도 실행 가능해야 한다. Python 런타임을 새로 만들지 않으며 uv workspace에서는 frontend-only 서비스 폴더를 제외한다.
- 독립 브라우저 테스트는 `services/law-calendar/tests`에서 정적 파일 서버와 Vite 개발 서버만 사용한다. 챗봇·모델 서버 테스트 도우미를 import하거나 서버를 띄우지 않는다. 기존 챗봇의 회귀 검사는 그대로 유지한다.
- CI에서 두 프론트엔드를 각각 설치·타입 검사·테스트·빌드하고, 독립 캘린더 E2E를 기본 pytest에 포함한다.
- Phase 2 조회 API도 별도 calendar 서비스에 둔다. 브라우저는 calendar origin의 공개 승인 데이터만 읽으며 챗봇 인증 쿠키·모델 토큰·모델/RAG API에 접근하지 않는다. monitor는 오프라인 수집/검토/공개 데이터 전달자로만 연결한다.
- 실제 서브도메인 이름, DNS·TLS·호스팅은 배포 시 확정한다. 다른 서브도메인만으로 격리가 보장된다고 보지 않으며, 캘린더 경로를 챗봇 프로세스로 프록시하거나 챗봇 인증·모델 API를 노출하지 않는다. 기존 쿠키의 Domain을 부모 도메인으로 확대하지 않는다.

독립 루트 접속·API/인증 요청 0건·쿠키 발급 없음·production 자산에 챗봇/합성 데이터 부재·별도 빌드 성공을 검증한다. PR #67을 같은 브랜치에서 수정하며 병합·실제 모델 호출·운영 배포는 수행하지 않는다.

### 분리 작업 진행 기록

- 초기 통합안 d7244c2의 캘린더 소스·테스트를 services/law-calendar로 이동하고 챗봇 변경을 기준 main과 같게 되돌렸다. 분리 커밋은 b185111이다.
- 캘린더만의 최소 테스트 환경에서 E2E 4개 통과를 확인한 뒤 전체 회귀 환경을 구성했다. pydantic-core 버전 및 six 누락 문제를 uv.lock에 맞춰 해결하고 전체 753개 통과를 확인했다.
- b185111 macOS CI는 다른 752개가 통과했지만 production용 Python 정적 테스트 서버의 준비 확인이 시간 초과됐다. 시간을 늘리거나 검사를 생략하지 않고 테스트용 정적 서버를 Vite preview로 바꿨다. 실제 캘린더 배포는 정적 호스팅이며 Vite 서버 실행이 필수인 것은 아니다.
- README는 소개·주요 결과·사용법만 유지한다. 진행 과정·후속 API·배포 경계와 미확정 사항은 이 계획서에서 관리하고 상세 실측 결과는 docs/evals의 검증 기록에 보존한다.
- PR 갱신 전 챗봇 폴더의 기준 main 대비 변경 0건, 캘린더 소스·테스트의 새 서비스 이동 완료를 다시 확인한다.

### 병합 후 CI 수정 작업

- PR #67은 b185111 상태로 main의 d0fb7e7에 병합되었다. PR CI 41954818300과 main CI 41964288413 모두 production 정적 테스트 서버 준비 시간 초과로 752 통과 / 1 오류였다. 로컬에서 대기 중이던 preview 수정과 README 정리는 병합 커밋에 포함되지 않았다.
- d0fb7e7에서 신규 브랜치 `codex/fix-law-calendar-ci-20261105`와 분리 worktree를 만들고 대기 변경을 보존해 옮겼다. 기존 브랜치를 덮어쓰거나 운영 서비스를 변경하지 않는다.
- 수정 범위는 독립 캘린더 테스트 서버의 Vite preview 전환 및 실패 로그 보강, README의 과정 설명 제거, 이 계획서와 검증 기록 갱신이다. 준비 제한은 늘리지 않고 테스트도 생략하지 않는다.
- 별도 수정 PR의 CI가 통과한 뒤 보고한다. 새 PR 병합은 사용자 명시적 승인 후에만 수행하며 운영 배포·실제 모델 호출은 하지 않는다.

- 조사일: 2026-11-05 (UTC)
- 저장소: https://github.com/bhsong/lawbot
- 조사 기준: main 커밋 77e7aa0af8bbb5f43be245e988f5e326014e9184 (tree: 7913f64953241195b550760defaacb39d52961b8). 문서 기록 전 main과 작업 브랜치가 이 커밋에 있음을 재확인.
- 요구사항 기준: 대화에 제공된 PLAN.md 전문. 별도 LAW_CALENDAR_PLAN.md 첨부는 현재 작업 공간에서 확인되지 않음.
- 범위: Phase 0 실사와 Phase 1 UI 목업·대역 검증. 실제 데이터 연결·배포·실제 모델 호출 없음.
- 상태: Phase 1 UI 구현·로컬 검증 완료. Phase 0의 실제 데이터 전체 추적은 미완료.

## 1. 작업 상태와 제약

신규 브랜치 `codex/law-calendar-phase0-20261105`를 main에서 생성했고, 문서 기록 전 HEAD가 조사 기준 커밋과 같음을 확인했다. 초기 GitHub 403 오류는 연결 권한 수정 후 해소되었다. 로컬 clone은 환경 proxy 연결 오류로 실패하여 GitHub 연결 도구로 조사 및 문서 기록을 수행했다.

Phase 0 기록 커밋은 `0030cda`다. Phase 1 시작 시 추가 네트워크 권한으로 `/workspace/lawbot` 체크아웃에 성공했고, 해당 브랜치 HEAD `0030cda`와 깨끗한 status, 개발 worktree 하나를 확인했다. 운영 worktree가 아닌 분리된 클라우드 개발 환경에서 작업한다. 기존 다른 계획서·학습 작업·운영 데이터는 변경하지 않는다.

사용자 합의:
- 계획 보고 후 사용자가 Phase 1 UI 구현을 명시적으로 승인했다. Phase 2 이후 DB·API·수집 연결은 이번 구현 범위가 아니다.
- PR 병합은 해당 PR에 대한 사용자 명시적 승인 후에만 수행한다.
- 실제 모델 호출은 수행하지 않는다. 대역 검증과 실제 모델 미실행을 구분해 기록한다.
- 운영 배포·서비스 재시작은 수행하지 않는다. 사용자가 진행 중인 모델 학습 작업과 함께 배포할 수 있도록 후속 배포 절차만 정리한다.

## 2. 실제 구조

```text
AGENTS.md                         공통 작업 지침
pyproject.toml / uv.lock          uv workspace, 공통 검사 설정
services/chatbot/
  frontend/                      Vite + React + TypeScript
  src/lawbot/                    FastAPI 웹앱, 검색·응답·인증
  tests/                         단위·통합·Playwright E2E
services/monitor/
  config/targets.yaml            법령·행정규칙·서식 대상
  src/law_monitor/               Python CLI 수집·비교·보강·요약
  tests/fixtures/lawgo/          축약한 실제 법제처 응답
services/model-server/           OpenAI 호환 모델 서버
packages/lawbot-common/          서비스 공통 코드
tools/lawbot-tools/              조문 생성·갱신·평가 CLI
deploy/launchd/                  웹앱·모델 서버 실행 템플릿
docs/operations.md               운영·설치·검사 명령
```

최초 실사 기준 트리에는 CONTEXT.md, LAW_CALENDAR_PLAN.md, 루트 package.json이 없었다. CONTEXT.md를 읽었다고 보고할 수 없다. 대신 AGENTS.md, README.md, 각 pyproject.toml, frontend/package.json, 실제 코드·운영 문서를 확인했다. 다른 작업의 계획서와 실습 가이드는 수정하지 않았다.

## 3. 계획서와 다른 점 및 수정 방향

| 항목 | 실제 확인 | 적용 방향 |
| --- | --- | --- |
| Python 위치 | 루트 src/lawbot이 아니라 서비스별 패키지 | 수집은 services/monitor/src/law_monitor를 유지. 후속 조회 API는 별도 services/law-calendar 서비스에 추가 |
| 서비스 연결 | 루트 pyproject는 서비스끼리 import하지 않고 lawbot_common만 공유하도록 명시 | 웹앱이 monitor를 직접 import하지 않도록 공개 데이터 계약으로 연결 |
| React 라우터 | App.tsx는 로그인 확인 후 Chat 렌더링. 라우터 의존성 없음 | 챗봇 진입점은 원상 유지. 캘린더는 독립 Vite 앱의 /로 접속 |
| 서버 라우팅 | 챗봇 web.mount_spa는 /assets와 SPA fallback 지원, /api의 미등록 경로는 404 | 캘린더 정적 파일은 별도 공개 호스트가 제공. 챗봇 fallback에 연결하지 않음 |
| UI 시스템 | 자체 CSS 변수, Pretendard, 라이트·다크 모드. Tailwind/shadcn 없음 | 같은 시각 스타일을 독립 CSS로 유지하고 chatbot CSS를 import하지 않음 |
| 조회 서버 | 챗봇은 FastAPI 사용 | Phase 1은 정적 앱. 후속 FastAPI 조회 서버도 캘린더 전용으로 분리 |
| 입법예고 | 설정 키워드는 있으나 default_collectors는 legalize_law/legalize_admrule 둘뿐 | 수집기와 원천 계약을 후속 단계에서 추가해야 함 |
| 변경 이벤트 | law_amended/new/repealed 등 감지 이벤트, 공포·시행 날짜 메타데이터 | notice_published/effective 공개 일정과 별도 모델로 변환 |
| 기존 DB | SQLite state.db + JSON 이벤트·파일 스냅샷·diff | 수집 상태 DB를 공개용 DB로 그대로 노출하지 않음 |
| 승인 | processed_at은 요약 처리 여부, 승인 상태가 아님 | 별도의 검토·승인·감사 모델 필요 |
| diff | difflib unified diff 및 조문·부칙 블록 diff 존재 | 항·호 및 효력 시점별 비교는 추가 작업 |
| 요약 | 모델로 이벤트 요약 Markdown 작성 | 공개용 한 줄 요약·검토 이력·원문을 분리 |
| 공개 배포 | 챗봇은 Mac mini + launchd + Tailscale Serve, tailnet 내부. Funnel 사용 안 함 | 챗봇 비공개 경계를 유지하고 캘린더는 별도 서브도메인·정적 호스팅으로 배포 |
| RAG 최신성 | daily checks가 조문 생성·임베딩·전환·웹앱 재시작 가능 | Phase 5는 백지 구현이 아니라 기존 자동 갱신과 승인 정책 조정 필요 |

web.main은 load_app(cfg)를 거쳐 챗봇을 초기화한 뒤 앱을 만든다. 따라서 캘린더를 그 서버에 통합하지 않는다. 독립 정적 앱으로 분리하여 챗봇·모델 서버의 가용성과 인증에 영향을 받지 않게 한다.

## 4. 확인한 패키지와 실행 방식

- frontend/package.json: Node >=26, React/React DOM 19.3.1, TypeScript 7.0.2, Vite 8.3.4, Vitest 5.0.5. scripts는 dev/build/typecheck/test. FullCalendar·React Router·diff 라이브러리 없음.
- chatbot/pyproject.toml: Python >=3.14, FastAPI >=0.143.3, uvicorn >=0.54.0. 위 Python 의존성은 선언 범위이며 이번 보고서에서 잠금 버전으로 단정하지 않음.
- 루트 workspace는 macOS 기준 해석 설정. 모델 서버는 MLX 사용. Linux에서 전체 uv sync가 된다고 가정하지 않음.
- 웹앱: `uv run lawbot-app`. monitor: `uv run law-monitor bootstrap|collect|replay|summarize|check|daily`.
- 수집 모듈 실행이 필요하면 `uv run python -m law_monitor.cli ...`. 계획서의 모든 Python 명령을 lawbot.<module>로 통일하는 것은 실제 구조와 맞지 않음.

## 5. 모니터링 입출력과 재사용 범위

수집은 legalize-kr/legalize-kr 및 legalize-kr/admrule-kr Git 이력을 읽고 법제처 API로 개정문·개정 이유·시행 메타데이터·서식을 보강한다. 법률 대상은 13개 상위 폴더이며 그 안의 법률·시행령·시행규칙을 추적한다. 소득세법·부가가치세법 등 조세도 포함해 챗봇 README의 7개 노동법 범위보다 넓다. 행정규칙과 별표·서식도 대상이다.

기본 실행 데이터는 services/monitor/data (LAW_MONITOR_HOME으로 분리 가능). 입력 커서부터 새 커밋별로 이벤트를 만들고 내용 기반 event_id로 중복을 막는다. 원문 old/new 파일 사본, unified diff와 조문별 chunks를 보존한다. state.db에는 git_cursor/items/seen_posts/events/runs가 있다. seen_posts 테이블 존재만으로 게시물 수집 완료를 의미하지 않는다.

이벤트의 detected_at은 감지 시각이고 저장 폴더도 그 날짜다. dates.promulgation/effective는 원문 메타데이터다. Git commit 날짜가 공포일일 수 있어 감지·게시 날짜로 쓰면 안 된다. old/new는 Git 개정판 비교이며 해당 시행일 직전·직후 유효 조문을 자동 보증하지 않는다.

재사용 가능: 원문 사본, 내용 해시, 중복 제거, 실패 격리, 실행 로그, KST 시각, 실행 잠금, retry HTTP 경로, 부칙 원문과 조문시행일자문자열 보강. 추가 필요: 입법예고 수집, 안정 조문 식별자/버전 효력 구간, 조항별 시행 이벤트, 승인 CLI와 감사 로그, 공개 조회 API.

문서상 launchd는 매일 06:30 실행한다. 실제 운영 등록·최종 성공 시각·DB 백업 여부는 이번 환경에서 확인하지 못했다. daily는 collect → checks → summarize이며 checks에는 lawbot-articles-update --restart가 있으므로 이번 조사에서는 실행하지 않았다.

## 6. 실제 데이터 추적 결과와 미완료 기준

### 시행 후보: 소득세법 시행규칙

기존 스파이크 기록과 fixtures/lawgo/law_286379.json을 확인했다. 신판 MST 286379, 법령ID 007507, 공포일 2026-05-22, 기본 시행일도 2026-05-22지만 조문시행일자문자열은 `20260701:제100조제26호`다. 비교 구판 fixture는 law_284987.json이다. 별표시행일도 5월 22일/7월 1일로 나뉜다.

코드 경로는 LegalizeGitCollector.emit → old/new 원문·조문 diff → LawGoEnricher._law의 article_effective 보강 → EventStore JSON/diff → State.events 저장이다. 이는 머리말 시행일 하나로 모든 조문을 달력에 배치하면 틀릴 수 있음을 입증한다. fixture는 축약 응답이며 기존 조사 기록을 이번 라이브 호출 결과로 취급하지 않았다. 실제 운영 이벤트 JSON/DB와 공식 직전·직후 조문을 연결한 끝까지의 검증은 미완료다. 서식 변경을 조문 시행 검증 완료로 대신하지 않는다.

### 입법예고

수집기·공개 API·실제 이벤트 fixture가 없어 한 건의 전체 추적을 완료할 수 없다. docs/evals/2026-11-02-monitor-spike-lawmaking.md에 따르면 국민참여입법센터는 기존 LAW_OC와 별개 신청 계정이 필요하고, 과거 호출은 HTTP 200 본문에 401이었다. 국회는 열린국회정보 키가 필요하며 정확한 API·응답 필드는 미확인이다. 현재 키 발급 여부는 미확인이다.

따라서 계획서의 “입법예고/시행 각각 실제 1건을 끝까지 추적” 기준은 충족하지 못했다. Phase 0을 전체 완료로 표시하지 않는다.

## 7. Phase 1 구현 계획 및 적용 사항

1. 정상 개발 체크아웃에서 원격·HEAD·status·worktree와 지침을 확인하고 기존 신규 브랜치 codex/law-calendar-phase0-20261105를 이어간다. 이 문서는 대화의 원 계획을 바탕으로 작성한 실사·적용 계획이며 원문 전체를 복제한 문서는 아니다. 원문 첨부 확보 시 내용을 보존해 별도 수록한다.
2. services/law-calendar/frontend의 독립 main.tsx에서 캘린더를 렌더링한다. 별도 서브도메인의 /가 진입점이며 chatbot App/main/인증 코드는 원상 유지한다. 독립 package.json·lock·Vite 설정·dist를 사용한다.
3. 월간 달력, 월 이동/오늘/날짜 선택, KST 기준 오늘, 파란 입법예고/주황 시행 표시와 텍스트 건수, 선택일별 두 목록 구현. 모바일 세로 순서와 데스크톱 2열 목록 지원.
4. 상세는 native dialog 기반으로 초기 포커스·모달 탭 이동·Escape·닫은 뒤 포커스 복귀를 검증한다. Before/After는 데스크톱 2열, 모바일 세로 스택. 원문 텍스트와 표시용 강조를 분리하고 비교 불가 상태를 둔다.
5. 로컬·테스트 전용 합성 fixture에 “예시 / 실제 법령 아님”을 명시한다. production 경로에서는 fixture 모듈을 동적으로 가져오지 않도록 개발 모드 분기를 두고, 승인 데이터 미연결 안내와 빈 화면을 제공한다. 단순 배지만으로 가상 법령을 운영에 노출하지 않는다.
6. 상·하단 고지, 출처·게시/공포/시행/의견기한·수집/검증 시각, 빈 날짜, 로딩·오류·갱신 지연·더 보기 상태를 테스트용 데이터 공급자로 재현한다. 실제 API·외부 수집·LLM 호출은 Phase 1에 연결하지 않는다.

Phase 1 변경 파일:

| 위치 | 변경 |
| --- | --- |
| services/law-calendar/frontend/ | 독립 package/lock·main·styles·Vite/TS 설정, 캘린더 컴포넌트·개발 예시·Vitest 테스트 |
| services/law-calendar/tests/ | 모델·챗봇 fixture 없이 루트 접속·미인증·모바일·키보드·상세·bundle 격리 검사 |
| services/law-calendar/README.md, README.md | 독립 실행·정적 빌드·서브도메인 배포 경계 안내 |
| pyproject.toml, .github/workflows/ci.yml | frontend-only 서비스 workspace 제외, 독립 E2E 등록, 두 frontend 각각 빌드·검증 |
| services/chatbot/ | 통합 시도 변경을 되돌려 최종 PR은 기준 main 대비 변경 없음 |
| docs/plans/LAW_CALENDAR_PLAN.md | 실제 구조 차이, 적용 사항 및 결과 기록 |
| docs/evals/2026-11-05-law-calendar-phase1.md 및 README.md | 실제 검증 후 결과와 목록 기록 |

FullCalendar·Tailwind·shadcn은 우선 추가하지 않는다. 선택 중심의 월간 grid를 기존 스타일로 구현하되 날짜 키보드 이동(방향키, Home/End, 월 이동), 윤년·월 경계·포커스 처리를 완료 기준에 넣는다. 접근성을 만족하지 못하면 달력 라이브러리 채택을 다시 판단한다.

적용 사항:

- 월간 grid와 두 목록, 개발용 상태 미리보기, 더 보기, 전체화면 모바일 dialog와 데스크톱 2열 비교를 구현했다.
- 날짜 계산은 UTC 연산으로 KST 일자 문자열을 유지하고, 오늘은 Asia/Seoul에서 구한다. 날짜 클릭은 외부 수집이나 LLM을 호출하지 않는다.
- `import.meta.env.DEV` 분기 안에서만 demo를 동적 import한다. production은 빈 데이터를 사용하며 query string으로 예시를 켤 수 없다. production 자산에서 합성 원문·고유 마커 부재를 브라우저 테스트로 검사한다.
- 현재 diff는 원문을 그대로 보존한 단일 변경 구간 강조다. 항·호별 구조화 diff와 실제 법적 효력 검증은 후속 단계이며 이번 화면 타입은 공개 API 스키마가 아니다.
- StrictMode의 effect 정리 중 발생하는 native close 이벤트가 새 dialog를 닫던 문제를 수정했다. native modal에 명시적 Tab 경계 처리를 더해 주소창으로 포커스가 빠지지 않도록 했다.
- 기존 챗봇의 frontend/main.tsx와 tests/test_web.py를 기준 main 상태로 되돌리고 Root 및 캘린더 코드를 제거했다. 최종 PR에서 services/chatbot 전체는 기준 main과 동일하다. 캘린더 UI·테스트는 별도 서비스에만 있다.

로컬 UI 확인은 services/law-calendar/frontend에서 `npm ci`, `npm run dev`를 실행하고 Vite가 표시하는 개발 주소의 `/`로 접속한다. Python·API·모델 서버는 필요하지 않다. 개발 예시는 KST 오늘에 배치한다. 일반 production 빌드는 예시 없는 빈 화면이며 실제 API 연결은 Phase 2 범위다.

## 8. Phase 2 이후 DB/API 전략 초안

Phase 1 DB migration은 없다. 후속 단계에서는 별도 calendar DB를 사용해 monitor state.db와 큐 의미를 보존한다. schema version을 기록하는 순방향 마이그레이션과 적용 전 백업·복원 절차를 두고, 개발 DB는 운영 DB와 분리한다. WAL, busy timeout, FK, 인덱스는 운영 쓰기/읽기 방식과 함께 검증한다.

수집 측 adapter가 calendar의 laws/versions/article_versions/change_events/article_changes/source_snapshots/review_audit에 정규화·upsert한다. 웹은 공개 읽기 계약만 이용한다. 기본은 검토 대기이며 event와 article_change 양쪽 승인, 철회·정정 상태를 함께 필터링한다. processed_at을 승인으로 변환하지 않는다. 승인 후 원문·요약 수정 시 재검토가 필요하다.

월 집계·일 목록·상세는 캘린더 전용 서버에서 같은 공개 조건을 사용한다. 한 이벤트가 여러 조문을 바꿀 때 notice_count는 예고 문서 수, effective_count는 당일 시행 조문 변경 수로 정의하는 안을 권장하며 Phase 2 계약에 명시해야 한다. 날짜/시각/날짜 미확정을 구분하고, 검증되지 않은 시행일은 달력에 배치하지 않는다. 챗봇의 OpenAPI 비활성화 설정과 분리하여 캘린더 API schema export·타입 생성 방식을 결정한다.

## 9. 검증 계획과 결과 기록

아래는 저장소 지원 환경의 검증 명령이다. Phase 0에서는 명령만 확인했고 Phase 1에서는 별도 Linux 테스트 venv로 동일 검사를 실행했다. 상세 환경 차이와 결과는 [검증 기록](../evals/2026-11-05-law-calendar-phase1.md)에 있다. fish에서 heredoc 없이 실행할 수 있다.

```fish
cd services/law-calendar/frontend
npm ci
npm run typecheck
npm test
npm run build
cd ../../..
cd services/chatbot/frontend
npm ci
npm run typecheck
npm test
npm run build
cd ../../..
uv run pytest
uv run ruff check
uv run ruff format --check
uv run pyright
```

검증 항목: UI-01~04, 월 경계·윤년·KST 오늘, production 예시 차단, 키보드·dialog 포커스, / 직접 로그인·SSE·조문·피드백 회귀, 미등록 /api 404. 실제 모델 E2E·모델 스모크·품질 평가는 이번 범위에서 미실행이다. 명령 확인은 테스트 통과를 뜻하지 않는다.

| 단계 | 작업 브랜치/커밋 | 주요 변경 파일 | 테스트 명령 | 결과 | 미해결 |
| --- | --- | --- | --- | --- | --- |
| Phase 0 | codex/law-calendar-phase0-20261105 / 0030cda | docs/plans/LAW_CALENDAR_PLAN.md | 코드·문서 읽기 및 기준 커밋 재확인 | 실사 기록 완료 / 전체 완료 기준 미충족 | CONTEXT/첨부 파일 부재, 실제 이벤트 2유형 전체 추적 |
| Phase 1 | codex/law-calendar-phase0-20261105 / 이 결과 기록과 같은 분리 커밋 | 위 변경 목록 | 두 frontend typecheck/test/build, 독립 E2E, pytest, ruff, pyright, compileall, uv lock --check | 분리 후 calendar 12개·chatbot 19개·Python 전체 753개 통과(독립 E2E 4개 포함) | 실제 API 미연결, 실제 모델 미실행, 새 커밋 macOS CI 별도 확인 |
| Phase 2 | codex/law-calendar-phase2-20261105 / 2ce30a7, PR #69 병합 a59ea74 | 독립 API/DB/schema, frontend 연결, CI·사용법·검증 기록 | pytest, 두 frontend 검사·빌드, ruff, pyright, compileall, 두 lock check, schema --check | 로컬 Python 774개·calendar Vitest 14개·chatbot 19개 및 macOS CI 41968175722 통과 | 실제 수집·공식 효력 검증은 후속 |
| Phase 3 | codex/law-calendar-phase3-20261105 / 이 기록과 같은 구현 커밋 | services/law-calendar의 v2 DB·어댑터·검토 CLI·테스트, 계획·사용법·검증 기록 | 기본 pytest, 두 frontend 검사·빌드, ruff, pyright, compileall, 두 lock check, schema --check | 오프라인 흐름 구현·Python 798개·calendar Vitest 14개·chatbot 19개 및 품질 검사 통과, macOS CI 별도 확인 | 입법예고 키·응답/수집기, 실데이터 시행 전후 검증, 조항 효력 자동 판정·운영 연결 미완료 |
| 자동 처리·보류 UI | codex/law-calendar-auto-holds-20261105 / 이 기록과 같은 커밋, PR #70 후속 | calendar 자동 판정·v3 DB·보류 API/타입·읽기 전용 dialog·검사, PLAN/evals·사용법 | 기본 pytest, 두 frontend 검사·빌드, ruff, pyright, compileall, lock/schema | Python 817개·캘린더 Vitest 16개·챗봇 19개 및 품질 검사 통과, macOS CI 별도 확인 | 외부 수집·스케줄·공식 효력 비교 자동 검증·보류 수정 기능은 제외 |
| 06:30 import 연결 | codex/law-calendar-daily-import-20261105 / 이 기록과 같은 커밋, PR #71 후속 | calendar sync/검사, monitor generic checks·설정·plist·검사, 사용법·PLAN/evals | 기본 pytest, 두 frontend 검사·빌드, lint/type/compileall/lock/schema | Python 836개·캘린더 Vitest 16개·챗봇 19개 통과, macOS CI 별도 확인 | 운영 환경/DB 준비·실제 launchd 등록·배포 미실행, 입법예고 실수집 없음 |
| Phase 4 | 미시작 | 미정 | 미실행 | 미실행 | 조항별 효력·공개 배포·백업·이용 조건 |
| Phase 5 | 미시작 | 미정 | 미실행 | 미실행 | 기존 RAG 자동 갱신과 승인 정책 조정 |

## 10. 남은 결정

Phase 1 합성 UI 작업에는 대상 법령 전체 확정이 필요하지 않다. 실제 데이터 연결 전에는 공개 범위(기존 13개 폴더와 행정규칙/서식까지인지 노동법만인지), 입법예고 원천과 인증, 캘린더 전용 공개 호스트·DNS·TLS·호스팅, CLI 승인 운영자, 요약 생성 정책과 이용 조건·고지 검토를 확정해야 한다. 현재 챗봇의 tailnet 제한을 임의로 해제하지 않는다.
