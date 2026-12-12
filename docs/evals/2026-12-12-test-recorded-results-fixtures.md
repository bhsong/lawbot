# 기록 결과 테스트 고정 데이터 분리 검증

[계획](../archives/test-recorded-results-fixtures.md)

- 변경: `test_scoring.py`·`test_eval_data.py`·`test_eval_v4.py::test_classify_saved_test_results`가 `results/` 대신 `services/chatbot/tests/fixtures/recorded_results/`(원본 9개 파일의 모든 행, 테스트가 읽는 열만, 820KB)를 읽는다. 기대값은 바꾸지 않았다. `results/` 원본과 `docs/` 링크는 그대로다.
- 실행 환경: 클라우드 컨테이너(Linux). 루트 의존성(torch) 설치 실패로 세 테스트 파일은 `uv run --no-project --with pytest --with-editable packages/lawbot-common --with-editable services/chatbot --with-editable tools/lawbot-tools`로 실행했다. 저장소 전체 기본 테스트는 CI에서 확인한다.

## Red → Green

| 단계 | 방법 | 결과 |
| --- | --- | --- |
| Red | `git archive`로 `docs/`·`results/`를 뺀 사본에 `git init` 후 세 테스트 파일 실행 (변경 전) | 13개 실패(파일 없음), 104개 통과 |
| Green | 같은 방법 (변경 후, 인덱스 트리로 만든 사본) | 117개 통과 |
| 저장소 | 같은 세 테스트 파일 | 117개 통과 |

## 결과

| 층 | 명령 | 결과 |
| --- | --- | --- |
| 단위 | 위 세 테스트 파일 | 117개 통과 |
| 린트 | `ruff check`, `ruff format --check` (변경한 테스트 3개) | 통과 |
| 저장소 전체 기본 테스트 | CI `uv run pytest` | PR CI에서 확인 |
| 실제 모델 E2E·모델 스모크·평가 | — | 실행 안 함(모델 호출 없는 변경) |
