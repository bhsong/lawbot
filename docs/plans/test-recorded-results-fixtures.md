# 계획: 기록 결과를 읽는 테스트를 테스트 고정 데이터로 분리

- 작성: 2026-12-12 KST. 기준 `main` `59de989`.
- 요청: 코드 제출본에서 `results/`를 빼도 기본 테스트가 통과하도록, 테스트가 읽는 기록 결과를 테스트 폴더로 옮긴다. 사용자와 합의한 방식은 원본을 옮기지 않고, 테스트가 쓰는 열만 뽑은 사본을 `services/chatbot/tests/fixtures/recorded_results/`에 두는 것이다.
- 문제: 아래 13개 테스트가 `results/`의 파일을 직접 읽어, `results/`가 없으면 파일 없음으로 실패한다. 모두 평가 도구(`tools/lawbot-tools`)의 채점·거절 판정·실패 유형 분류가 기록된 결과를 그대로 재현하는지 보는 회귀 테스트다.
  - `test_scoring.py`: `refusal_v1_4bit.csv`, `oos_v1_4bit.csv`, `scored_sllm_mlx_4bit.csv`, `scored_oracle_4bit.csv`, `scored_sllm_mlx_4bit_hybrid.csv`
  - `test_eval_data.py`: `oos_v1_4bit.csv`, `refusal_v1_4bit.csv`
  - `test_eval_v4.py::test_classify_saved_test_results`: `results/v4/*_pro_concise_rr.csv`

## 변경

- 고정 데이터 규칙(모든 파일에 같은 규칙): 원본의 모든 행을 순서대로 유지하고, 테스트와 테스트가 부르는 평가 도구 함수가 읽는 열만 남긴다. 값은 원본 문자열 그대로 복사한다(다시 직렬화하지 않음).
  - v4 분류 테스트는 `classify`가 읽는 `retrieval`·`answers`·`oos`·`refusal` 4개만 둔다. `classify`가 새로 쓰는 `fail_`과 쓰지 않는 `summary_`는 두지 않는다.
- 세 테스트 파일이 `results/` 대신 고정 데이터 폴더를 읽게 한다. 기대값(건수, 점수, 실패 유형 합계)은 바꾸지 않는다.
- 고정 데이터 폴더의 `README.md`에 원본 경로, 원본 커밋, 남긴 열을 적는다.
- `results/`의 원본, `docs/` 기록과 링크, 평가 도구가 결과를 쓰는 위치(`results/`)는 그대로 둔다.

## 검증

- Red: `git archive`로 `results/`를 뺀 사본에서 13개 실패를 확인한다(2026-12-12 확인함).
- Green: 같은 방식으로 `results/`를 뺀 사본에서 세 테스트 파일이 모두 통과한다. 저장소에서도 통과한다.
- 기본 테스트 전체(CI), ruff·pyright.
