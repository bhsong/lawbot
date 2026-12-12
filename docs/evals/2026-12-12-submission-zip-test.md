# 제출용 zip을 새로 풀어 테스트 (2026-12-12)

- 대상: PR #233 병합 커밋 `6260b8a`와 같은 트리(head `502872b`). zip은 아래 명령으로 만들었고 크기는 3.4MB.
- 환경: 클라우드 컨테이너(Linux, Python 3.14). torch를 받을 수 없어 `uv sync` 대신 패키지별 설치로 실행했다. 두 화면은 `npm ci && npm run build`로 빌드했다.

```zsh
git archive --format=zip --prefix=lawbot/ -o ~/lawbot-code.zip HEAD -- . ':!docs' ':!results' ':!AGENTS.md' ':!CLAUDE.md' ':!GEMINI.md' \
  ':!data/decree_exp' ':!data/eval' ':!data/labor_eval_keywords.csv' ':!data/labor_qa_full_v3.csv' ':!data/oos_eval.csv' \
  ':!data/refusal_hard_cases.csv' ':!data/scope_controls.csv' ':!data/v4/answer_key_v4.csv' ':!data/v4/qa_full_v4.csv' \
  ':!data/v4/split_v4.csv' ':!data/v4/decree_ctx_*' ':!data/v5/answer_key_tax_v5.csv' ':!data/v5/qa_tax_v5.csv' \
  ':!data/v5/split_tax_v5.csv' ':!data/v5/qa_reasoning_val.csv'
```

| 실행 | 결과 | 실패 내역 |
| --- | --- | --- |
| 압축만 풀고 기본 명령 (`.git` 없음) | 3,062 통과, 50 실패, 10 오류 | `dataset` 33(데이터 없음), git 저장소 필요 3(`test_feedback` 2, `test_settings` 1), 환경 문제 23, `uv sync` 생략 1 |
| `git init` 뒤 README의 데이터 없는 사본 명령(`-m '… and not dataset'`) | 3,064 통과, 24 실패, 1 오류 | 환경 문제 23, `uv sync` 생략 1, 커밋 없는 저장소 1(`test_feedback.py::test_like_saves_full_turn`) |

- 환경 문제 23건은 저장소에서도 같은 항목이다: `test_api_client` 11, `test_build_articles` 7, `test_mon_summary` 2, `test_model_hours_script` 1, `test_web` 1, torch 없는 `test_ms_embeddings` 수집 오류 1.
- `uv sync` 생략 1건: `source-hub/tests/test_daily.py::test_daily_publish_command_reaches_installed_cli_help`는 `uv sync`가 설치하는 `law-calendar` 명령을 부른다.
- `test_like_saves_full_turn`은 피드백에 기록되는 git 커밋 해시를 요구하므로, `git init`만 하고 커밋이 없으면 실패한다. 사용자 결정에 따라 git이 없거나 저장소가 아니면 실패하도록 그대로 둔다.
- 처음 `/tmp` 아래에 풀었을 때 캘린더 테스트 71건(실패 62, 오류 9)이 추가로 실패했다. 게시 폴더 안전 검사가 모든 사람이 쓸 수 있는 상위 폴더(`/tmp`)를 거부하기 때문이며, 홈 폴더 아래에서는 모두 통과했다.
- 실제 모델 E2E·모델 스모크·품질 평가: 실행 안 함.
