# 피드백 저장 테스트의 커밋 단언 완화 (2026-12-12)

[계획](../archives/test-feedback-commit-optional.md)

- 변경: `test_feedback.py::test_like_saves_full_turn`의 `row['commit']`(값이 있어야 통과)을 테스트가 `git rev-parse HEAD`로 직접 구한 값과 비교하게 바꿨다. 커밋이 있으면 실제 해시를, 없으면 `None`을 확인한다. 처음에는 `feedback.commit()`과 비교했으나, 앱이 기록한 값도 같은 함수에서 와서 그 함수의 회귀를 놓친다는 리뷰 지적으로 바꿨다. 앱 코드는 바꾸지 않았다.
- 환경: 클라우드 컨테이너(Linux, Python 3.14). 기준 `main` `16c4c87`.

| 층 | 방법 | 결과 |
| --- | --- | --- |
| Red | 작업 트리 사본에서 `git init`만 하고(커밋 없음) 이 테스트 실행 | 1 failed (`row['commit']`이 `None`) |
| Green | 같은 사본에서 바꾼 테스트 실행(리뷰 반영 후 다시 확인) | 1 passed |
| 저장소(커밋 있음) | `test_feedback.py` 전체(리뷰 반영 후) | 75 passed |
| 기본 테스트 전체(저장소, 커밋 있음) | 루트에서 `-m 'not models and not network and not e2e_live'` | 3,099 passed, 22 failed, 1 error. 변경 전과 같은 환경 문제 항목(`test_api_client` 11, `test_build_articles` 7, `test_mon_summary` 2, `test_model_hours_script` 1, `test_web` 1, torch 없는 `test_ms_embeddings` 수집 오류) |
| 린트 | `ruff check .`, `ruff format --check .` | 통과 |
| 실제 모델 E2E·모델 스모크·품질 평가 | — | 실행 안 함 |

- 제출용 zip을 풀고 `git init`만 한 사본에서 남던 이 1건이 사라진다. `.gitignore` 판정을 확인하는 2개는 git 저장소가 없으면 그대로 실패한다(사용자 결정).
