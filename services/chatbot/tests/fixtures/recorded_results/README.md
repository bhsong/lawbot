# 기록 결과 사본

평가 도구의 채점·거절 판정·실패 유형 분류가 과거 기록을 그대로 재현하는지 보는 테스트(`test_scoring.py`, `test_eval_data.py`, `test_eval_v4.py::test_classify_saved_test_results`)가 읽는 고정 데이터입니다. 테스트가 `results/` 없이 돌도록 원본에서 뽑았습니다.

- 원본: 레포 최상위 `results/`의 같은 이름 파일 (`main` `59de989` 기준). 원본과 `docs/` 기록은 그대로 둡니다.
- 규칙: 원본의 모든 행을 같은 순서로 두고, 테스트와 테스트가 부르는 평가 도구 함수가 읽는 열만 남깁니다. 값은 원본 문자열 그대로이며 UTF-8(BOM)·LF로 씁니다.
- v4 분류 테스트용으로는 `classify`가 읽는 `retrieval`·`answers`·`oos`·`refusal`만 둡니다.

| 파일 | 행 | 남긴 열 |
| --- | ---: | --- |
| `refusal_v1_4bit.csv` | 200 | test, id, context_ids, answer, refusal |
| `oos_v1_4bit.csv` | 82 | id, category, answer, refusal |
| `scored_sllm_mlx_4bit.csv`, `scored_oracle_4bit.csv`, `scored_sllm_mlx_4bit_hybrid.csv` | 각 100 | id, answer, cite_ok, cite_strict, total |
| `v4/retrieval_pro_concise_rr.csv` | 2,075 | id, emb_rank, rr_rank |
| `v4/answers_pro_concise_rr.csv` | 200 | id, eval_cat, retrieved, top3, refusal, cite_v4, cited, group_score, total_v4, missing_groups, must_not_hits, finish, answer |
| `v4/oos_pro_concise_rr.csv` | 122 | id, scope, source, refusal, cited, cites_law, cite_gold, retrieved_law, top3, finish, answer |
| `v4/refusal_pro_concise_rr.csv` | 200 | id, test, refusal, cited |
