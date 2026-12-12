# 계획: 학습·평가 데이터를 읽는 테스트를 고정 데이터와 데이터 검사로 나누기

- 작성: 2026-12-12 KST. 기준 PR #233 head `2fd9f76`.
- 요청: 코드 제출본(zip)에서 임베딩 학습·평가 데이터(아래 "제외 대상")를 빼도 기본 테스트가 통과하게 한다. 테스트에 필요한 것만 테스트 폴더로 가져온다. 데이터 자체를 검사하는 테스트는 데이터가 없으면 검사할 대상이 없으므로 `dataset` 마커로 구분하고, 데이터 없는 사본에서는 이 마커를 빼고 실행한다.
- 제외 대상(약 19M): `data/decree_exp/`, `data/eval/`, `data/labor_eval_keywords.csv`, `data/labor_qa_full_v3.csv`, `data/oos_eval.csv`, `data/refusal_hard_cases.csv`, `data/scope_controls.csv`, `data/v4/{answer_key_v4,qa_full_v4,split_v4}.csv`, `data/v4/decree_ctx_*`, `data/v5/{answer_key_tax_v5,qa_tax_v5,split_tax_v5,qa_reasoning_val}.csv`.
- 현재: 테스트별로 연 파일을 기록해 보니 66개 테스트(+수집 단계 1곳)가 제외 대상을 읽는다. 저장소의 `data/`와 운영 데이터는 바꾸지 않는다.

## 분류 규칙 (모든 테스트에 같은 규칙)

1. 데이터의 성질(행 수, ID, 분할, 파일 사이 관계, 기록 수치 재현, DB 왕복의 바이트 일치)을 확인하는 테스트는 `dataset` 마커를 붙이고 지금처럼 `data/`를 읽는다. 단언은 바꾸지 않는다.
2. 평가·채점·검토 코드가 맞게 동작하는지 확인하는 테스트는 고정 데이터를 읽는다.
3. 한 테스트에 두 가지가 섞여 있으면 둘로 나눈다. 데이터 수치 단언은 `dataset` 테스트에 그대로 두고, 코드 동작은 고정 데이터로 확인한다. 코드 테스트에서 데이터 건수를 적은 기대값(예: val 1,110문항)은 같은 고정 데이터에서 계산한 값으로 바꾼다. 해당 숫자는 `dataset` 테스트가 계속 지킨다.

## 고정 데이터 (`services/chatbot/tests/fixtures/eval_data/`)

- `data/`와 같은 상대 경로로 둔다.
- 만드는 규칙(모든 파일에 같은 규칙, 값은 원본 문자열 그대로):
  - 100KB 이하 파일은 원본 전체를 복사한다(`oos_eval`, `scope_controls`, `refusal_hard_cases`, `qa_reasoning_val`, m5의 작은 JSON).
  - 그보다 큰 파일은 행을 추린다. 남길 ID 집합 S = 각 질문 세트의 (eval_cat, 분할 열) 묶음마다 앞 5행 ∪ 표본·문맥 파일(`decree_ctx_*`)의 앞 5행 ∪ 기존 기록 결과 고정 데이터(`recorded_results/`)에 나오는 ID. 질문·분할·키워드·문맥 파일은 S에 든 ID의 행만, 답안 키 파일은 남은 질문이 가리키는 키의 행만 원본 순서로 남긴다. JSON 문항 목록(`general.json`)은 앞 5개만 남긴다.
- 고정 데이터 폴더의 `README.md`에 원본 커밋, 규칙과 파일별 행 수를 적는다.
- `dataset` 테스트 하나를 더해, 전체 복사한 파일은 원본과 바이트가 같고 추린 파일의 행은 원본의 행이라는 것을 확인한다(원본이 바뀌면 고정 데이터를 다시 만들라는 신호).

## 테스트에서 고정 데이터로 바꾸는 방법

- `conftest.py`에 `eval_fixtures` 픽스처를 둔다. 평가 데이터를 읽는 모듈(`eval_v4`, `eval_reasoning`, `eval_m5`, `feedback_review`, `db.dataset_import`)의 경로 속성 중 `data/` 아래이고 같은 상대 경로가 고정 데이터에 있는 것만 고정 데이터 경로로 바꾼다(monkeypatch, 테스트가 끝나면 원래대로). 하나의 규칙이며 항목별 목록을 두지 않는다. 앱 코드는 바꾸지 않는다.
- `test_e2e_live.py`는 수집 단계에서 `data/`의 고정 질문을 읽는다. 질문 원문은 그대로 두고, 읽는 시점을 테스트 실행 시점으로 옮긴다(`e2e_live`는 기본 실행에서 빠지므로 데이터 없는 사본에서 수집 오류가 나지 않게).
- `pyproject.toml`에 `dataset` 마커를 등록한다. 기본 실행과 CI에서는 지금처럼 함께 실행한다(제외하지 않음).

## 예상 분류

- `dataset`: `test_qa_split`(v4 분할·순서 재현), `test_v5_data`(세금 질문·분할), `test_eval_v4`(test·val 분할과 표본, 2026 개정 반영, 범위 밖 재분류 건수, v5 질문 분리 건수), `test_eval_data`(범위 밖·대조군·거절 사례 스키마), `test_decree`(val 수치 재현, 저장된 문맥 일치), `test_eval_reasoning`(고정 val 세트 분리), `test_eval_m5`(고정 세트 순서), `test_feedback`(평가셋 건수, 새 테스트로 분리), `test_export_dataset_snapshot`·`test_migrate_csv_to_sqlite`·`test_admin_api`(실제 데이터 DB 왕복·행 수).
- 고정 데이터: 위를 뺀 나머지(평가 단계 실행·이어하기, 재채점, 채점 규칙, 검토 화면의 평가셋 제외, M5 명령줄, reasoning 평가 진단, 범위 밖 판정 재현, 하위법령 단계, 프롬프트 형식 등). 숫자는 구현하며 확정해 기록한다.

## 검증

- Red: `git archive`로 제외 대상을 뺀 사본에서 `-m 'not dataset and …'`로 실행하면 데이터 파일 없음으로 실패한다.
- Green: 같은 사본에서 `dataset`을 뺀 기본 테스트가 모두 통과한다(이 환경에서 원래 실패하는 환경 문제 항목은 따로 구분). 저장소에서는 `dataset`을 포함한 기본 테스트 전체가 지금과 같은 결과다.
- ruff check·format, CI.
- 결과는 `docs/evals/2026-12-12-test-eval-data-fixtures.md`에 기록한다. README의 테스트 안내에 데이터 없는 사본의 실행 방법과 `dataset` 테스트가 "실행 안 함"이라는 점을 적는다.
