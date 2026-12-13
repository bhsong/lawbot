# 제출용 zip 재확인: 새로 받은 main으로 (2026-12-13)

- 대상: GitHub에서 새로 clone한 `main` `2d0a4aa`(README 테스트 순서 수정 포함). zip 명령은 [이전 기록](2026-12-12-submission-zip-test.md)과 같고 크기는 3.4MB. clone과 다른 폴더(홈 폴더 아래)에 풀고 `git init`.
- 환경: 클라우드 컨테이너(Linux x86_64, root, git 2.43.0). 네트워크가 PyTorch와 Playwright 브라우저 내려받기 호스트를 막는다.
- zip 내용: `docs/`, `results/`, 에이전트 문서, 학습·평가 데이터 0건.

## README 순서대로 설치

| 단계 | 결과 |
| --- | --- |
| `git init` | 됨 |
| `uv sync` | torch 내려받기 차단으로 실패(컨테이너 문제). `uv sync --no-install-package torch`로 대신 |
| 챗봇 화면 빌드 | 됨 |
| 독립 서비스 3개 `uv pip install --no-deps -e …` | 됨 |
| `uv sync --locked --project services/law-calendar` | 됨 |
| `uv run playwright install chromium` | 브라우저 호스트 차단(컨테이너 문제). 미리 설치된 브라우저에 맞춰 `playwright==1.63.0`으로 대신 |
| 캘린더 화면 빌드 | 됨 |

## README 테스트 안내

| 명령 | 결과 |
| --- | --- |
| `uv run pytest -m 'not models and not network and not e2e_live and not dataset'` | 3,058 passed, 10 failed, 1 error |
| `uv run ruff check`, `uv run ruff format --check` | 통과 |
| `uv run pyright` | torch 미설치 1건 |
| 챗봇 화면 `npm run typecheck && npm test` | 통과, 58 tests |
| 캘린더 화면 `npm run typecheck && npm test` | 통과, 65 tests |

- 남은 실패·오류 11건과 pyright 1건은 모두 컨테이너 환경 문제다: `test_build_articles` 7(git 2.44 이상 필요), `test_mon_summary` 2(root 실행), `test_model_hours_script` 1(프로세스 시간), torch 없는 `test_ms_embeddings` 수집 오류 1.
- 지난 확인의 캘린더 화면 테스트 55건 실패는 README 순서 수정으로 없어졌다.

## 실행 확인

| 명령 | 결과 |
| --- | --- |
| `uv run lawbot-app` (`.env` 없음) | 설정 오류 4개(모델 서버 주소·토큰, 생성 서버 주소, 로그인 정보)로 시작 거부 |
| `uv run python -m lawbot_model_server.check` (`.env` 없음) | 포트·토큰·제공 모델 미설정으로 FAIL |
| `LAWBOT_ENV_FILE=.env.example uv run python -m lawbot.check_deploy` | v5 조문 데이터·매니페스트·하위법령·system 프롬프트·리랭커 설정 OK, 계산기 7개 켜짐. FAIL은 `.env.example`의 주소 자리표시자(`<모델 서버 포트>`)뿐 |

- `.env` 없이 `check_deploy`를 돌리면 기본 프로필(v4)로 점검해 계산기 7개가 "근거 조문 본문 변경"으로 꺼짐 WARN이 나온다. 저장소에서도 같으며, `.env.example` 설정(v5)에서는 모두 켜진다.
- 챗봇 구동에는 모델 파일(임베딩·리랭커)과 이 맥의 OpenAI 호환 생성 서버가 필요하다.
