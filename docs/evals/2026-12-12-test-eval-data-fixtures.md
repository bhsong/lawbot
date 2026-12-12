# 학습·평가 데이터 테스트 고정 데이터 분리와 `dataset` 마커 (2026-12-12)

[계획](../archives/test-eval-data-fixtures.md) · PR #233

## 요약

- 학습·평가 데이터를 입력으로 쓰는 테스트 48개가 `services/chatbot/tests/fixtures/eval_data/`의 사본(1.1M)을 읽는다. 원본의 해당 파일은 약 19M이다.
- 데이터 자체를 검사하는 테스트 33개에 `dataset` 마커를 붙였다(기존 30개, 새로 만든 3개). 이 테스트들은 지금처럼 `data/`를 읽는다. 기본 실행과 CI에서는 그대로 실행된다.
- `test_e2e_live.py`는 수집 단계에서 `data/`를 읽지 않도록, 시나리오 질문을 실행할 때 읽는다. 질문 원문은 바뀌지 않았다.
- 학습·평가 데이터와 `results/`를 뺀 사본에서 `-m 'not dataset'`으로 실행하면 데이터 관련 실패가 80건에서 0건으로 줄었다.

## 분류

규칙: 데이터의 성질을 확인하는 테스트는 `dataset`이고, 코드 동작을 확인하는 테스트는 사본을 읽는다. 두 가지가 섞인 테스트는 둘로 나눴다.

- **`dataset` 33개**
  - `test_qa_split` 2개, `test_v5_data` 2개.
  - `test_eval_v4` 5개: test·val 분할과 표본, 2026 개정 반영, 범위 밖 재분류 건수, v5 val 세금 질문 2,052개(새 테스트).
  - `test_eval_data` 4개: 범위 밖·대조군·거절 사례 스키마, 사본이 원본 값을 지키는지(새 테스트).
  - `test_decree` 2개, `test_eval_reasoning` 1개, `test_eval_m5` 1개, `test_scoring` 1개(참고 답안 650개 만점).
  - `test_feedback` 1개: 평가셋 건수를 모은 새 테스트. 기존 v5·reasoning 건수 테스트를 바꿨다.
  - `test_export_dataset_snapshot` 2개, `test_migrate_csv_to_sqlite` 11개(8개 세트 왕복과 행 수, 알 수 없는 답안 키, CLI 점검, 전체 검증), `test_admin_api` 1개.
  - DB 가져오기는 `DATASETS`에 고정된 행 수를 확인하므로, v4·v5 세트를 DB로 가져오는 테스트는 추린 사본으로 돌릴 수 없어 `dataset`으로 두었다.
- **사본 사용 48개**
  - 평가 단계 실행과 이어하기, 재채점, 채점 규칙, 기록 결과 재채점(`test_scoring`), 범위 밖 판정 재현.
  - v5 질문 분리 논리, 검토 화면의 평가셋 제외, M5 명령줄, reasoning 평가 진단, 하위법령 단계와 프롬프트 형식, 질문 세트 가져오기(CRLF, 중복 가져오기).
- **기대값을 바꾼 곳:** 코드 테스트에 적혀 있던 데이터 건수만 같은 사본에서 계산한 값으로 바꿨다. 원래 숫자는 `dataset` 테스트가 그대로 확인한다.
  - val 1,110 → `len(load_test('val'))`
  - 답변 표본 250 → `len(answer_sample(...))`
  - 세금 val 2,052 → `len(load_tax('val'))`
  - D_tax 표본 100 → `min(100, len(tax))`

## 시험

환경: 클라우드 컨테이너(Linux, Python 3.14). 기준은 PR #233 head `2fd9f76`에 이번 변경을 더한 작업 트리다.

| 층 | 명령·방법 | 결과 |
| --- | --- | --- |
| Red | `git archive HEAD`에서 제외 대상과 `results/`를 지우고 `git init`한 사본에서 `services/chatbot/tests` 실행(`-m 'not models and not network and not e2e_live and not e2e_stub and not integration'`) | 78 failed, 22 errors(수집 오류 2 포함). 환경 문제 20건을 빼면 데이터 관련 80건 |
| Green(데이터 없는 사본) | 같은 방식의 작업 트리 사본에서 위 조건에 `and not dataset`을 더해 실행 | 2,255 passed, 20 failed. 실패는 모두 아래 환경 문제 항목이고 저장소에서도 똑같이 실패함 |
| 영향받은 테스트(저장소) | 바꾼 14개 테스트 파일, `dataset` 포함 | 391 passed |
| 기본 테스트 전체(저장소) | 루트에서 `-m 'not models and not network and not e2e_live'`, `dataset` 포함 | 3,099 passed, 22 failed, 1 error. 변경 전과 같은 환경 문제 항목(`test_api_client` 11, `test_build_articles` 7, `test_mon_summary` 2, `test_model_hours_script` 1, `test_web` 1, torch 없는 `test_ms_embeddings` 수집 오류) |
| 린트 | `ruff check .`, `ruff format --check .` | 통과 |
| CI | GitHub Actions | 푸시 후 확인 |
| 실제 모델 E2E·모델 스모크·품질 평가 | — | 실행 안 함(모델 호출 없음) |

- `dataset`으로 분류한 테스트 30개는 Red 실패 목록과 정확히 겹친다. 새로 만든 `dataset` 3개는 데이터 없는 사본에 원래 없던 테스트다.
- 데이터 없는 사본에서 `dataset` 테스트 33개는 실행 안 함이다. 통과로 세지 않는다.
- `git init`을 하지 않은 사본에서는 `.gitignore` 확인이 필요한 테스트 3개(`test_feedback` 2, `test_settings` 1)가 데이터와 관계없이 실패한다.
