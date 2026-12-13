# 제출용 zip 재확인: 로컬 생성 서버 전용 변경 뒤 (2026-12-13)

- 대상: `main` `9286a06`(PR #235 병합: 답변 생성을 이 맥의 로컬 서버로 한정, `LAWBOT_LLM_ALLOW_EXTERNAL`·`DATA_GO_KR_KEY` 삭제). zip 명령은 [이전 기록](2026-12-12-submission-zip-test.md)과 같고 크기는 3.4MB. 홈 폴더 아래 새 폴더에 풀고 `git init`.
- 환경: 클라우드 컨테이너(Linux x86_64, root, git 2.43.0). 네트워크가 PyTorch와 Playwright 브라우저 내려받기 호스트를 막는다.
- zip에는 `docs/`, `results/`, 에이전트 문서, 학습·평가 데이터가 없다(`data/` 아래 해당 파일 0건). 압축을 푼 코드에서 `LAWBOT_LLM_ALLOW_EXTERNAL`·`DATA_GO_KR_KEY`는 "설정할 수 없는 변수" 거부를 확인하는 테스트 1곳에만 나온다.

## 설치 (README 순서)

| 단계 | 결과 |
| --- | --- |
| `uv sync` | torch 차단으로 `uv sync --no-install-package torch`로 대신(컨테이너 문제) |
| 챗봇 화면 빌드 | 됨 |
| `uv pip install --no-deps -e services/law-calendar -e services/erp-updates -e services/source-hub` | 됨 |
| `uv sync --locked --project services/law-calendar` | 됨 |
| `uv run playwright install chromium` | 브라우저 호스트 차단(컨테이너 문제). 미리 설치된 브라우저에 맞춰 `playwright==1.63.0`으로 대신 |

## 테스트 (`uv run pytest -m 'not models and not network and not e2e_live and not dataset'`)

| 실행 | 결과 |
| --- | --- |
| README 순서대로 | 3,014 passed, 31 failed, 24 errors |
| 캘린더 화면을 빌드(`cd services/law-calendar/frontend && npm ci && npm run build`)한 뒤 `services/law-calendar`만 다시 실행 | 323 passed (위 실패·오류 중 55건이 모두 통과) |

- 55건의 원인은 하나: 캘린더 화면 테스트가 빌드된 화면을 읽는데("Build the independent calendar frontend first"), README 테스트 안내에서 캘린더 화면 빌드가 `uv run pytest` 다음 줄에 있었다. README를 고쳐 빌드를 pytest 앞으로 옮겼다(이 기록과 같은 커밋).
- 남은 11건은 이전과 같은 컨테이너 환경 문제: `test_build_articles` 7(git 2.44 이상 필요), `test_mon_summary` 2(root 실행), `test_model_hours_script` 1(프로세스 시간), torch 없는 `test_ms_embeddings` 수집 오류 1.
- 이전 기록의 `test_daily` 1건(캘린더 전용 환경 없음)은 README에 추가한 `uv sync --project services/law-calendar` 단계로 해결됐다.

## 실행

| 명령 | 결과 |
| --- | --- |
| `uv run lawbot-app` (`.env` 없음) | 설정 오류 4개(모델 서버 주소·토큰, 생성 서버 주소, 로그인 정보)로 시작 거부 |
| `LAWBOT_LLM_BASE_URL=https://api.example.com/v1`로 `uv run lawbot-app` | "LAWBOT_LLM_BASE_URL은 이 맥의 http://127.0.0.1:<포트>/v1 형식만 허용합니다"로 시작 거부 |

- 챗봇 구동에는 이전과 같이 모델 파일(임베딩·리랭커)과 이 맥의 OpenAI 호환 생성 서버가 필요하다.
