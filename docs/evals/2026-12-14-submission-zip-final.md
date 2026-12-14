# 제출용 zip 최종 확인 (2026-12-14)

- 대상: GitHub에서 새로 clone한 `main` `f9c8fda`(PR #236 조문 이미지 표시 수정, 서비스 README 제외 포함). 크기 3.5MB, 파일 582개. 홈 폴더 아래에 풀고 `git init`.
- 환경: 클라우드 컨테이너(Linux x86_64, root, git 2.43.0). torch와 Playwright 브라우저 내려받기 호스트가 막혀 `uv sync --locked --no-install-package torch`와 미리 설치된 브라우저에 맞춘 `playwright==1.63.0`을 썼다.

```zsh
git archive --format=zip --prefix=lawbot/ -o ~/lawbot-code.zip HEAD -- . ':!docs' ':!results' ':!AGENTS.md' ':!CLAUDE.md' ':!GEMINI.md' \
  ':(exclude,glob)services/*/README.md' \
  ':!data/decree_exp' ':!data/eval' ':!data/labor_eval_keywords.csv' ':!data/labor_qa_full_v3.csv' ':!data/oos_eval.csv' \
  ':!data/refusal_hard_cases.csv' ':!data/scope_controls.csv' ':!data/v4/answer_key_v4.csv' ':!data/v4/qa_full_v4.csv' \
  ':!data/v4/split_v4.csv' ':!data/v4/decree_ctx_*' ':!data/v5/answer_key_tax_v5.csv' ':!data/v5/qa_tax_v5.csv' \
  ':!data/v5/split_tax_v5.csv' ':!data/v5/qa_reasoning_val.csv'
```

- 서비스 README 제외는 `glob` 형식으로 쓴다. 그냥 `services/*/README.md`로 쓰면 `*`가 `/`도 건너 테스트 데이터 README까지 빠진다.

## zip 내용

| 확인 | 결과 |
| --- | --- |
| `.env`, `models/`, `node_modules/`, `.venv/`, `dist/`, `results/`, `feedback/`, DB 파일, `.git/` | 0건 |
| `docs/`, `AGENTS.md`·`CLAUDE.md`·`GEMINI.md` | 0건 |
| `.env` 계열 | 예시 파일 3개(`.env.example`, `.env.dev.example`, `services/monitor/.env.example`)만 |
| 학습·평가 데이터 원본 | 0건. 이름이 같은 파일은 `services/chatbot/tests/fixtures/eval_data/` 아래의 축약 사본뿐 |
| 마크다운 | 루트 `README.md`, 테스트 데이터 README 2개. 상대 링크 8개 중 깨진 링크 0 |

## 설치와 검사 (README 순서)

| 검사 | 결과 |
| --- | --- |
| 설치·두 화면 빌드 | 됨(위 torch·Playwright 대체 외) |
| `uv run pytest -m 'not models and not network and not e2e_live and not dataset'` | 3,059 통과, 10 실패, 1 수집 오류. 모두 컨테이너 환경: git 2.43(`test_build_articles` 7), root(`test_mon_summary` 2), 타이밍(`test_model_hours_script` 1), torch 없음(`test_ms_embeddings`) |
| ruff check · format | 통과 |
| pyright | torch import 1건 외 오류 없음 |
| 챗봇 화면 typecheck · test | 통과 · 62 통과 |
| 캘린더 화면 typecheck · test | 통과 · 65 통과 |
| 실제 모델 E2E · 모델 스모크 · 품질 평가 | 실행 안 함 |
