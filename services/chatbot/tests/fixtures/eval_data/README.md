# 학습·평가 데이터 사본

`data/`의 학습·평가 데이터를 입력으로 쓰는 테스트가 읽는 고정 데이터입니다. `data/`와 같은 상대 경로로 두며, 데이터를 뺀 사본에서도 기본 테스트가 돌게 합니다.

- 원본: 레포 최상위 `data/`의 같은 경로 파일 (PR #233 head `2fd9f76` 기준). 원본은 그대로 둡니다.
- 읽는 방법: `conftest.py`의 `eval_data` 픽스처가 평가 모듈(`eval_v4`, `eval_reasoning`, `eval_m5`, `feedback_review`, `db.dataset_import`)의 `data/` 아래 경로 중 이 폴더에 같은 상대 경로가 있는 것을 이 폴더로 바꿉니다. `dataset` 마커가 붙은 테스트는 데이터 자체를 검사하므로 바꾸지 않고 `data/`를 읽습니다.
- 확인: `test_eval_data.py::test_eval_fixtures_come_from_data`(`dataset`)가 이 폴더의 값이 원본과 같은지 봅니다. 원본이 바뀌면 같은 규칙으로 다시 만듭니다.

## 만드는 규칙

값은 원본 문자열 그대로 둡니다. 파일 종류마다 아래 규칙 하나를 모든 파일에 똑같이 적용합니다.

1. 100KB 이하 파일은 원본을 그대로 복사합니다.
2. 질문 세트(질문·분할·답안 키)와 표본 문맥 파일은 행을 추립니다. 남길 ID는 각 분할 파일의 (`eval_cat`, `split_emb`, `split_sllm`) 묶음마다 앞 5행과 `v4/decree_ctx_dq_val200.csv`의 앞 5행입니다. 질문·분할·문맥 파일은 이 ID의 행만, 답안 키는 남은 질문이 가리키는 키의 행만 원본 순서로 남깁니다.
3. 채점 기준표 `labor_eval_keywords.csv`는 모든 행을 두고, 평가 코드와 기본 테스트가 읽지 않는 열(`oracle_context_ids`, `oracle_prompt`, `reference_len`)만 뺍니다. 기록 결과 사본(`../recorded_results/`)의 모든 문항을 다시 채점하는 데 쓰입니다.
4. 100KB보다 큰 JSON 문항 목록(`eval/m5/general.json`)은 `items`의 앞 5개만 둡니다.

기본 테스트가 읽지 않는 파일(`decree_exp`의 실험 결과, `v4/answer_key_v4.csv`, `v4/decree_ctx_val200*.csv`, `labor_qa_full_v3.csv`)은 두지 않습니다.

| 파일 | 행 (사본 / 원본) |
| --- | ---: |
| `decree_exp/qa_decree_v4.csv`, `decree_exp/split_decree_v4.csv` | 26 / 4,096 |
| `eval/m5/general.json` (`items`) | 5 / 600 |
| `eval/m5`의 나머지 JSON | 원본 그대로 |
| `labor_eval_keywords.csv` | 650 / 650 (열 12 / 15) |
| `oos_eval.csv`, `refusal_hard_cases.csv`, `scope_controls.csv`, `v5/qa_reasoning_val.csv` | 원본 그대로 |
| `v4/decree_ctx_dq_val200.csv` | 7 / 200 |
| `v4/qa_full_v4.csv`, `v4/split_v4.csv` | 50 / 7,618 |
| `v5/qa_tax_v5.csv`, `v5/split_tax_v5.csv` | 25 / 13,680 |
| `v5/answer_key_tax_v5.csv` | 8 / 1,745 |
