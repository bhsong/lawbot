# 모델 서버 사용 기반 기동·미사용 정지 검증

[PR B 계획](../archives/model-on-demand.md#pr-나누기) · [운영 절차](../operations.md#launchd-모델-사용-기반-기동정지)

## Red

기준 커밋 `9b9c6e0`의 임시 사본에 새 테스트를 적용했다. 실제 모델·launchd에는 접속하지 않았다.

| 대상 | `pytest` 실패 원인 |
| --- | --- |
| 공통 사용 마커 | `test_model_use.py`의 3개 케이스에서 마커 모듈이 없음 |
| 셸 스케줄러 | `test_apply_from_last_use`에서 3601초 된 마커로 두 서비스를 내려야 하지만 `bootout` 0회 |
| 웹 인증 및 질문 | `test_only_authenticated_use_touches_model_marker`에서 인증된 전용 API가 없어 401 대신 405, `test_question_waits_once_without_replaying_search`에서 준비 상태 이벤트 0회 |
| 조문 갱신 | `test_only_changed_articles_wake_models_before_build_and_restart`에서 첫 `/health` 시점에 마커가 없어 갱신 실패 |
| 대역 브라우저 E2E | `test_cold_generation_shows_preparing_then_answers`에서 내려간 생성 대역에 질문했을 때 `모델 준비 중` 상태가 나타나지 않음 |

## 검증 명령과 결과

| 명령 | 결과 |
| --- | --- |
| `uv run --no-sync pytest --basetemp <임시 디렉터리> --junitxml=<임시 XML> --show-capture=no --tb=line` | 3,114개 통과, 기본 마커에서 10개 제외, 298.22초. 단위·계약·통합·대역 E2E 포함 |
| `uv run --no-sync ruff check --output-format=github` | 통과 |
| `uv run --no-sync ruff format --check` | 652개 파일 통과 |
| `PYRIGHT_PYTHON_IGNORE_WARNINGS=1 uv run --no-sync pyright` 및 `services/law-calendar/src`, `services/erp-updates/src`, `services/source-hub/src` 지정 검사 | 네 범위 모두 오류·경고·정보 0건 |
| `uv run --no-sync python -m law_calendar.schema --check` | 통과 |
| 채팅 SPA: `npm run typecheck && npm test && npm run build` | 타입 검사 통과, 5개 파일·56개 테스트 통과, 빌드 성공. Vite의 기존 설정 로더 호환성 경고가 표시됨 |
| `plutil -lint -- deploy/launchd/com.lawbot.model-hours.plist.example` 및 `sh -n deploy/model-hours/lawbot-model-hours` | 모두 통과. `RunAtLoad`, `WatchPaths`, `StartInterval=300`, 기존 정각·30분 항목은 기본 테스트에서 확인 |

대역 브라우저에서 실제로 `모델 준비 중`이 보인 뒤 생성 대역을 복구했고, 답변이 표시되면서 안내가 사라졌다. 가짜 시계로 60초 한도, 두 서버의 한도 공유, 미사용·미래 시각·운영 시간 밖 정지, 조문 변경 때만 기동, 준비 실패 시 재시작하지 않음을 확인했다.

첫 기본 전체 실행에서 계산 평가의 실행 후 모델 목록 조회에 불필요한 `timeout=None`을 넘겨 대역 검증 12건이 실패했다. 대기 한도가 있는 실행 전 경로에만 시간 제한을 넘기고, 실행 후에는 이전과 같이 한 번 조회한다.

실제 모델 E2E·모델 스모크·품질 평가는 실행 안 함. 운영 트리·설정·launchd 작업과 실제 모델 서비스는 변경하지 않았다.

## PR B 리뷰 보완

기준 `be0d7a0`. 준비가 끝났거나 화면 열기로 미리 기동한 서버도 임베딩·리랭크·로컬 생성 모델의 id와 revision을 다시 비교한다. 마지막 확인 후 60초가 지나면 질문 전에 확인하고, 불일치를 한 번 감지하면 웹앱을 다시 시작할 때까지 검색을 거절한다. 화면 열기는 여전히 준비를 기다리지 않는다.

- 스케줄러는 `bootout` 직전에 마커를 다시 읽고, 웹 질문과 조문 갱신은 스트리밍·재시작이 끝날 때까지 하트비트를 유지한다. 마커 작성·읽기는 심볼릭 링크, 일반 파일이 아닌 경로, 다른 사용자의 파일을 거절한다.
- 준비 probe는 하나의 절대 기한을 공유한다. 응답 본문이 계속 조금씩 도착해도 기한을 넘기지 않는다. 대기 중 브라우저 연결이 끊기면 재개 요청을 보내지 않고 다음 질문에 슬롯을 넘긴다.
- 요약할 이벤트가 있는 로컬 monitor, `check_deploy --wake`, 승인된 실제 모델 검증은 사용을 표시한 다음 준비를 확인한다. 요약이 꺼져 있거나 이벤트가 없을 때, 그리고 스케줄러 내부 probe는 사용을 표시하지 않는다. 평가 요청 경로에는 `LAWBOT_MODEL_HOURS` 제한을 추가하지 않았다.
- 접속 오류·HTTP 오류에서 준비 로그와 CLI 오류에 서버 주소가 포함되지 않는다. 역할, 오류 유형, 해당하는 경우 HTTP 상태만 진단에 사용한다.

### 리뷰 Red → Green

- Red: 모델이 같은 id로 바뀐 뒤 질문이 검색까지 진행됐다. 느린 준비 응답이 질문 슬롯을 놓지 않았고, 스케줄러는 중간에 갱신된 마커를 무시했다. 하트비트, 준비 게이트, 주소 비노출 및 마커 파일 안전 대역도 수정 전 실패를 확인했다.
- Green: 관련 테스트 111개가 통과했다. 느리게 응답하는 대역과 다운 대역만 사용했다. 실제 모델 E2E와 모델 스모크의 준비 실패 경로에서 추론 요청을 보내지 않았다.

### 리뷰 최종 검증

| 명령 | 결과 |
| --- | --- |
| `uv run --no-sync pytest -q --basetemp <임시 디렉터리> --junitxml=<임시 XML> --show-capture=no --tb=line` | 3,136개 통과, 기본 마커에서 10개 제외, 348.39초. 단위·계약·통합·대역 브라우저 E2E 포함 |
| `uv run --no-sync ruff check --output-format=github` · `uv run --no-sync ruff format --check` | 통과. 포맷 655개 파일 확인 |
| `PYRIGHT_PYTHON_IGNORE_WARNINGS=1 uv run --no-sync pyright` · CI의 `services/law-calendar/src`, `services/erp-updates/src`, `services/source-hub/src` 타입 검사 | 네 범위 모두 오류·경고·정보 0건 |
| `uv run --no-sync python -m law_calendar.schema --check` · `uv lock --check --offline` | 통과 |
| `plutil -lint -- deploy/launchd/com.lawbot.model-hours.plist.example` · `sh -n deploy/model-hours/lawbot-model-hours` | 통과 |

SPA 소스는 변경하지 않아 프런트엔드 전용 검사는 실행하지 않았다. 실제 모델 E2E·모델 스모크·품질 평가는 실행 안 함. 운영 트리·설정·LaunchAgents·실행 중인 서비스는 변경하지 않았다.

## PR B 리뷰 보완: monitor 장시간 요약 하트비트

- Red (`a01489b`): `test_local_summary_keeps_models_in_use_only_for_pending_model_work[on]` 실패. 준비 요청 시 마커 파일은 있었지만 하트비트가 시작되지 않았다.
- Green: 가짜 시계로 준비 대기와 61분짜리 완료 요청에서 매분 마커가 갱신됨을 확인했다. 성공·준비 실패·HTTP 오류·예외 뒤 하트비트가 멈췄다. 요약이 꺼져 있거나 이벤트가 없으면 마커 생성, 준비 요청, 완료 요청이 모두 없었다.
- 첫 검증 실패 1건: 준비 오류에만 적용하던 주소 비노출 단언을 새 HTTP 오류 케이스에도 적용했다. 단언 범위를 바로잡고 두 테스트 범위를 다시 실행했다. 운영 코드의 오류 처리는 변경하지 않았다.

| 명령 | 결과 |
| --- | --- |
| `uv run --no-sync pytest -q services/monitor/tests --basetemp <임시 디렉터리> --show-capture=no --tb=short` | 176개 통과, 기본 마커에서 1개 제외, 44.17초 |
| `uv run --no-sync pytest -q --basetemp <임시 디렉터리> --show-capture=no --tb=short` | 3,138개 통과, 기본 마커에서 10개 제외, 308.65초. 단위·계약·통합·대역 E2E 포함 |
| `uv run --no-sync ruff check --output-format=github` · `uv run --no-sync ruff format --check` | 모두 통과, 포맷 655개 파일 확인 |
| `PYRIGHT_PYTHON_IGNORE_WARNINGS=1 uv run --no-sync pyright` · `services/law-calendar/src`, `services/erp-updates/src`, `services/source-hub/src` 지정 검사 | 네 범위 모두 오류·경고·정보 0건 |

기본 테스트 실행 중 달력 UI의 대역 HTTP 서버가 닫힌 로그 스트림에 쓰면서 `ValueError`를 출력했다. pytest는 실패 없이 종료했다. 실제 모델 E2E·모델 스모크·품질 평가는 실행 안 함. 운영 트리·환경 파일·launchd·실행 중인 서비스는 변경하지 않았다.
