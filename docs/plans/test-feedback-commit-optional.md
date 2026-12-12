# 계획: 피드백 저장 테스트가 커밋 없는 저장소에서도 통과하게 하기

- 작성: 2026-12-12 KST. 기준 `main` `16c4c87`.
- 문제: `services/chatbot/tests/test_feedback.py::test_like_saves_full_turn`의 마지막 단언 `... and row['commit']`은 피드백 기록에 git 커밋 해시가 꼭 있어야 한다고 요구한다. 앱(`lawbot.feedback.commit()`)은 커밋을 알 수 없으면(`.git` 없음, `git init` 뒤 커밋 없음) `None`을 기록하도록 되어 있다. 그래서 제출용 zip을 풀고 `git init`만 한 사본에서 이 테스트만 실패한다(기록: `docs/evals/2026-12-12-submission-zip-test.md`).
- 범위: 테스트 단언 하나. 앱 코드와 다른 테스트는 바꾸지 않는다. `.gitignore` 판정을 확인하는 `test_dir_must_be_ignored`, `test_db_path_accepts_ignored_relative_path`는 사용자 결정대로 git 저장소가 없으면 실패하게 둔다.

## 변경

- `row['commit']`(값이 있기만 하면 통과)을 테스트가 `git rev-parse HEAD`로 직접 구한 값과 비교하게 바꾼다.
  - 커밋이 있으면 실제 해시가 기록됐는지, 없으면 `None`이 기록됐는지 확인한다.
  - 기대값을 앱의 `feedback.commit()`에서 가져오지 않는다. 앱이 기록한 값도 그 함수에서 오므로, 그 함수가 잘못 `None`을 내도 통과하게 된다(리뷰 지적).
  - DB의 `commit_sha`가 같은 값인지는 바로 위 단언이 이미 확인한다.

## 검증

- Red: 작업 트리 사본에서 `git init`만 하고(커밋 없음) 이 테스트를 돌리면 실패한다.
- Green: 같은 사본과 커밋이 있는 저장소 모두에서 통과한다.
- 기본 테스트 전체, ruff check·format, CI.
