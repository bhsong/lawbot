# 법령 캘린더 화면 정리와 서식 감지일 연결

작성: 2026-12-03 (UTC). 기준 main `620c922`, 작업 브랜치 `fix/calendar-layout-and-news`. 합성 파일·임시 DB·로컬 정적 사이트를 사용했으며 운영 데이터·실제 수집·모델 호출·배포·병합은 실행하지 않았다.

## 구현 결과

- 보류 버튼을 달력의 오른쪽 경계에 맞추고 수집/검증 시각·KST 기준·세무일정 확인 및 갱신 상태를 footer로 이동했다. 화면의 키보드 안내는 숨기고 날짜 키보드 탐색·설명 연결은 유지했다.
- 공개 ERP 탭 진입을 제거하고 `#erp`는 캘린더로 정규화했다. ERP 화면 모듈·수집기·설정·원천/피드·API·정적 내보내기는 보존했다. 기관별 소식은 기존 컴포넌트와 위치를 캘린더에서 재사용한다. 모바일로 옮겨진 패널이 달력 뒤에 가리는 현상은 공개 화면의 z-index로 해결했다.
- 기존 조문·공통 UI·챗봇 코드는 바꾸지 않고 공개 전용 월 달력에서 조문 시행일(주황), 세무 마감일(빨강), 서식 감지일(파랑)을 구분한다. 모바일 날짜 sheet에도 세 목록이 나타나며 서식만 있는 날짜도 열 수 있다.
- `lawgo_forms` 등록 이벤트 → 텍스트 경로/해시·이벤트 일치·출처 검사 → 별도 `form_changes` → 월 API → 정적 JSON → 날짜 목록으로 연결했다. 재실행 중복을 막고 실패는 재시도·관리자 가져오기 실패 조회에 남긴다. 최신 정상 `legalize_law` 수집을 전제로 기존 06:30 수집 후 sync가 처리하며 수집 주기를 추가하지 않았다.

## 날짜·저장 계약

| 자료 | 캘린더 날짜 | 세부 정보 |
|---|---|---|
| 조문 변경 | 검토/자동 판정한 조문별 시행일 | 기존 승인·보류·상세 계약 유지 |
| 세무일정 | 공식 신고·제출·납부 마감일 | 기존 국세청 스냅샷 유지 |
| 별표·서식 변경 | `detected_at`의 KST 날짜 | `dateBasis=detected`, 신설/변경/삭제, 공식 원문 링크 |

서식에 직접 연결된 `dates.effective_dates`의 단일 날짜는 `effectiveOn` 참고 정보다. 부모 법령에서 상속된 `dates.effective`는 사용하지 않으며 날짜가 없거나 여러 개면 시행일 미확인으로 표시한다. 어떤 경우에도 서식의 달력 위치를 시행일로 옮기지 않는다. 삭제는 종전 원문 링크로 구분한다.

DB v10은 v9에 테이블·날짜 색인만 추가한다. 명시적 migration은 `.pre-v10.backup`을 독점 생성하고 기존 법령·보류·감사 이력을 보존한다. API가 DB를 자동 변경하지 않는다. `GET /api/form-changes?month=YYYY-MM`의 `PublicFormChanges.items`를 같은 달의 `/data/form-changes/YYYY-MM.json`으로 내보내고 서식만 존재하는 과거 월도 월 색인에 포함한다. 공개 JSON에는 비공개 raw_event·파일 경로·원문 저장용 필드를 내보내지 않는다. Python 모델에서 TypeScript 계약을 생성했다.

## 실제 감지 범위 확인

근거는 `services/monitor/config/targets.yaml`, `law_monitor/enrich.py`, `law_monitor/attachments.py`, `services/erp-updates/config/sources.yaml`이다. 새로운 외부 요청은 하지 않았다.

| 요청 자료 | 기존 수집 경로 | 이번 연결 |
|---|---|---|
| 근로소득 간이세액표 | 소득세법 시행령 별표, ERP TAX-01 별표 2 | 등록된 별표 변경 알림 |
| 원천징수이행상황신고서 | 소득세법 시행규칙 서식, ERP TAX-03 서식 21 | 등록된 서식 변경 알림 |
| 원천징수세액환급신청서·원천징수영수증 등 | 소득세법 시행규칙의 별표·서식 전체 비교 | 해당 별표/서식 단위의 텍스트 차이가 감지되면 표시 |
| 그 밖의 조세특례제한법 서식 | 조세특례제한법 시행규칙 서식 비교 | 같은 감지 알림 계약 |

ERP의 선택된 두 자료만 옮기는 방식이 아니므로 기존 모니터의 넓은 서식 수집 결과를 연결한다. 법령 버전 변경 시 공식 `별표내용` 텍스트를 비교하며, 내용이 같고 PDF 바이트·레이아웃만 달라진 변경이나 추적 범위 밖 국세청 독립 게시 자료까지 모두 감지한다고 보장하지 않는다. 최초 수집은 기준본을 만들 뿐 전체 서식을 변경 이력으로 소급 생성하지 않는다. 운영 DB의 개별 자료 감지/공개 여부는 이번 클라우드 검증으로 확인하지 않았다.

## 검증

초기 Red에서 ERP 탭 잔존·footer 정보 누락과 미연결 서식 피드/목록/모바일 sheet를 재현한 뒤 구현했다. 최종 코드는 두 frontend 빌드 후 검사했다.

| 검사 | 결과 |
|---|---|
| 캘린더/ERP·기관 소식/마이그레이션/내보내기/서식 집중 검사 | 134개 통과; 추가 과거 월·관리형 수집 제외 검사는 전체 기본 검사에서 재검증 |
| 캘린더 frontend typecheck / Vitest / build | 통과 / 58개 통과 / 통과 |
| 챗봇 frontend typecheck / Vitest / build | 통과 / 56개 통과 / 통과 |
| Ruff lint / format, 전체 및 독립 서비스 Pyright | 통과 |
| compileall, schema --check, 루트·독립 3개 프로젝트 lock --check | 통과 |
| 기본 Python 전체 | 3,116개 통과, 별도 실행 대상 10개 deselected, 실패·skip 0개 (314.51초) |
| 실제 모델 E2E / 모델 스모크 / 품질 평가 | 실행 안 함 |
| 실제 운영 수집·배포·휴대폰 실기기 | 실행 안 함 |

브라우저 검사는 Chromium의 320·390·768·1440px 폭에서 보류/달력 우측 좌표 차이 1px 이하, 도움말 비노출·방향키 탐색, footer 위치, 기관 패널 위치·hover/키보드/터치·닫기, ERP 피드/이력 보존을 확인했다. 서식만 있는 날짜의 열기·뒤로/앞으로·Escape·포커스 복귀와 시행일 월에 잘못 배치되지 않는 동작도 확인했다. 320·390px 모바일 및 1440px 데스크톱의 실제 렌더 캡처에서 세 자료가 함께 표시되고 수평 넘침이 없는 것을 직접 확인했다. 합성 캡처는 공개 자료나 운영 결과가 아니다.

### 클라우드 검증 환경 차이

Linux Python 3.14.10 / Node 26.14.0을 사용했다. 루트 lock은 macOS 전용이므로 registry 버전을 별도 venv에 설치하고 PyTorch CPU·MLX CPU를 사용했다. 독립 캘린더는 자체 lock으로 `uv sync --locked --project services/law-calendar`도 수행했다.

첫 전체 실행은 **3,112개 통과·4개 실패**였다. 기존 macOS 스크립트 3개는 Linux `/bin/sh`의 job control 차이·PID 1의 고아 프로세스 미회수·`plutil` 부재에, 일일 게시 CLI help 1개는 미설치된 독립 venv에 원인이 있었다. 관련 저장소 코드·기대값·검사 개수를 바꾸지 않고 다음 실행 환경만 보완했다.

- 운영 스크립트 검사만 macOS `/bin/sh`와 같은 Bash 계열 POSIX 모드로 실행하는 임시 pytest plugin.
- `plistlib`로 실제 plist를 검증하는 Linux `plutil -lint` 호환 도구.
- Linux subreaper로 고아 테스트 프로세스를 회수하는 pytest 실행기.
- 자체 lock에 따른 독립 캘린더 venv 설치.

보완 후 기존 운영 스크립트 39개와 CLI help 1개는 별도 검사에서 통과했다. 위 호환 실행기·도구는 `/tmp`에만 두며 제품 코드와 PR에는 포함하지 않는다. macOS 원래 쉘·도구의 검증은 PR CI에서 별도로 확인한다.

두 번째 전체 실행은 **3,115개 통과·1개 실패**였다. 보조 실행기가 `python -m pytest`를 호출해 채팅 계약 기록의 `caller`가 `pytest`에서 `__main__.py`로 달라진 것이 원인이었다. 원래 `pytest` CLI 엔트리 포인트를 호출하도록 보조 실행기를 수정했으며 제품 코드나 계약 fixture는 변경하지 않았다.

수정한 실행기로 관련 41개를 통과시킨 뒤 전체를 다시 실행해 **3,116개 통과·실패 0개·skip 0개**를 확인했다. 코드 변경 없이 실행 환경만 보완했다. 기본 마커의 별도 실행 대상 10개는 deselected로 기록했다. 마지막 전체 결과는 단위·계약·통합·대역 E2E를 포함하며 실제 모델 호출 결과를 뜻하지 않는다.

기본 실행 명령은 `pytest --junitxml=...`, frontend는 각각 `npm run typecheck`, `npm test`, `npm run build`이며 린트/타입/계약은 `ruff check`, `ruff format --check`, `pyright`, `python -m law_calendar.schema --check`, `python -m compileall -q services packages tools`, `uv lock --check`를 사용했다. Linux 재실행은 임시 호환 plugin을 붙인 동일 기본 테스트 전체를 선택했다. 실제 모델·network·e2e_live 10개는 저장소의 기본 마커에 따라 별도 실행 대상으로 제외했으며 skip을 통과로 세지 않는다.
