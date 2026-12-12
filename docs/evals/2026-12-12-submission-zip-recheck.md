# 제출용 zip 재확인: README 절차로 설치·테스트·실행 (2026-12-12)

- 대상: `main` `9b7334f`(PR #234 병합 후). zip 명령은 [이전 기록](2026-12-12-submission-zip-test.md)과 같고 크기는 3.4MB. 홈 폴더 아래 새 폴더에 풀었다.
- 환경: 클라우드 컨테이너(Linux x86_64, root, git 2.43.0). 이 컨테이너의 네트워크는 PyTorch와 Playwright 브라우저 내려받기 호스트를 막는다.

## 설치

| README 단계 | 결과 |
| --- | --- |
| `git init` | 됨 |
| `uv sync` | torch 내려받기 차단으로 실패(컨테이너 문제). `uv sync --no-install-package torch`로 나머지 설치 |
| 화면 빌드 (`npm ci && npm run build`, 챗봇·캘린더) | 됨 |
| `uv run playwright install chromium` | 브라우저 호스트 차단으로 실패(컨테이너 문제). 미리 설치된 브라우저에 맞춰 `playwright==1.63.0`으로 대신 |

## 테스트 (`uv run pytest -m 'not models and not network and not e2e_live and not dataset'`)

| 실행 | 결과 |
| --- | --- |
| README대로 `uv sync` 뒤 바로 실행 | 2,529 passed, 17 failed, 71 errors. 오류 중 34건은 캘린더 API·source-hub·ERP 갱신이 설치되지 않은 수집 오류, 36건은 브라우저 미설치 |
| CI처럼 `uv pip install --no-deps -e services/law-calendar -e services/erp-updates -e services/source-hub`를 더하고 브라우저를 맞춘 뒤 | 3,077 passed, 11 failed, 1 error |

- 남은 12건
  - `test_build_articles` 7: git 2.44 이상 필요(이 컨테이너는 2.43).
  - `test_mon_summary` 2, `test_model_hours_script` 1: root 실행과 프로세스 시간 문제. 저장소에서도 같은 실패.
  - torch 없는 `test_ms_embeddings` 수집 오류 1.
  - `source-hub/tests/test_daily.py::test_daily_publish_command_reaches_installed_cli_help` 1: CI의 `uv sync --locked --project services/law-calendar`(캘린더 전용 환경)를 하지 않아 `law-calendar` 명령이 없음.
- README 보완 필요: 테스트 안내가 `uv sync` 뒤 `uv run pytest`만 적고 있어, CI가 하는 독립 서비스 3개 설치와 캘린더 전용 환경 준비가 빠져 있다.

## 실행

| 명령 | 결과 |
| --- | --- |
| `uv run python -m lawbot_model_server.check` (`.env` 없음) | 포트·토큰·모델 미설정으로 FAIL |
| `uv run lawbot-app` (`.env` 없음) | 설정 오류 4개(모델 서버 주소·토큰, 생성 서버 주소, 로그인 정보)로 시작 거부 |
| 테스트용 값으로 `.env`를 채운 뒤 모델 서버 점검 | 포트·토큰 OK, 임베딩·리랭커 모델 폴더 없음으로 FAIL |
| 같은 `.env`로 `uv run lawbot-app` | 모델 서버가 15초 안에 준비되지 않아 종료 |
| 캘린더 화면 개발 서버 (`npm run dev`) | 화면은 열림(200). 표시할 데이터(`/data/*.json`)가 없어 404 |

- 챗봇은 모델 파일(임베딩·리랭커)과 별도 생성 서버가 없어 답할 수 없다. Cloudflare는 실행 조건이 아니다(외부 접속·공개 사이트 게시용).
- 캘린더 데이터는 법령 변경 수집기(`law-monitor`, 법제처 Open API 인증키와 법령 원문 저장소 필요)가 만들기 때문에, zip만으로는 빈 캘린더다.
- 실제 모델 E2E·모델 스모크·품질 평가: 실행 안 함.
