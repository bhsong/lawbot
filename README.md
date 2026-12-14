# Lawbot: 노동·세무 법령 RAG 챗봇

[한국어](#한국어) | [English](#english)

---

## 한국어

### 소개

대한민국 노동법과 소득세·4대보험 법령 질문에 **조문을 근거로** 답하는 검색 증강 생성(RAG) 챗봇입니다. 질문과 가까운 조문을 튜닝한 임베딩 모델로 찾고, 리랭커로 3개를 고른 뒤, 답변 모델이 그 조문만 근거로 답합니다. 임베딩·리랭크·답변 생성이 모두 Apple Silicon 맥 한 대에서 로컬로 동작해 질문이 맥 밖으로 나가지 않습니다.

챗봇과 함께 법령 변경을 매일 수집·요약하는 수집기와, 시행일별 조문 변경을 보여 주는 공개 법령 캘린더가 같은 저장소에 있습니다.

> 학습 목적의 프로젝트입니다. 답변은 법률 자문이 아닌 참고 정보입니다.

> [!IMPORTANT]
> **압축 파일(zip)로 받은 경우**
>
> 제출용 압축본에는 학습·평가 데이터 일부(`data/v4/qa_full_v4.csv`, `data/v5/qa_tax_v5.csv`, `data/oos_eval.csv` 등)와 `docs/`, 서비스별 `README.md`가 들어 있지 않습니다. 그대로 `uv run pytest`를 실행하면 데이터 자체를 검사하는 `dataset` 마커 테스트 33건이 실패합니다. 압축을 푼 폴더에서 먼저 `git init`을 한 번 실행하고, 테스트는 아래 명령으로 실행하세요. 설치와 테스트 순서는 [설치](#설치)와 [테스트](#테스트)에 있습니다.
>
> ```zsh
> git init
> uv run pytest -m 'not models and not network and not e2e_live and not dataset'
> ```

---

### 주요 기능

#### 챗봇 (`services/chatbot`)

- **조문 근거 답변**: 답변마다 근거를 `법령명 제N조` 형식으로 밝힙니다. 화면 오른쪽(휴대폰은 하단 시트)에 실제로 인용한 조문과 검색만 된 조문을 나눠 보여 줍니다.
- **근거 부족 시 거절**: 검색한 조문으로 답할 수 없거나 범위 밖 질문이면 추측하지 않고 "확인할 수 없습니다"라고 답합니다.
- **시행령·시행규칙 첨부**: 법률 조문 3개와 별도로 관련 하위법령을 찾아 최대 2개를 함께 붙입니다.
- **계산기**: 계산을 요청하면 질문에서 숫자를 뽑아 규칙 기반으로 계산하고, 단계별 식과 근거 조문을 보여 줍니다. 값이 부족하면 무엇을 더 알려 달라고 안내합니다.
  - 노동: 퇴직금, 연차 일수, 주휴수당, 월 최저임금, 연장·야간·휴일 가산수당
  - 세금: 의료비 세액공제, 중도퇴사자 연말정산
- **스트리밍 화면**: React 화면에서 답변을 글자 단위로 받아 보여 주고, 검색·리랭킹·첫 토큰·완료 시간을 측정 줄에 표시합니다.
- **관리자 화면 (선택)**: 답변 피드백(👍·문제 신고) 검수와 학습 데이터 승격, 법령 캘린더 보류 항목 검토, 상담 기록 조회.

#### 법령 변경 수집기 (`services/monitor`)

- 추적 대상 법률·시행령·시행규칙·행정규칙과 별표·서식을 매일 확인해 **바뀐 것만** 변경 이벤트로 저장합니다.
- 변경 이벤트를 로컬 생성 모델로 요약하고, 챗봇의 조문 데이터를 자동으로 갱신합니다.

#### 법령 변경 캘린더 (`services/law-calendar`)

- 시행일 기준으로 어떤 조문이 바뀌는지 달력으로 보여 주는 공개 정적 사이트입니다(로그인 없음, Cloudflare Pages 게시).
- 조문을 누르면 신·구 원문을 나란히 놓고 바뀐 부분을 강조해 보여 줍니다. 국세청 세무일정과 간이세액표·신고 서식 변경도 같은 달력에 표시합니다.
- 시행일을 부칙에서 확실히 판정한 항목만 자동 공개하고, 모호한 항목은 보류해 관리자가 검토합니다.

#### 보조 서비스

- `services/erp-updates`: 수집한 법령 사본에서 ERP 업무에 필요한 고시·별표·서식을 골라 검토 후 피드로 내보냅니다.
- `services/source-hub`: 법령·기관 소식 수집원의 등록·변경 이력을 관리합니다.

---

### 구성

```
브라우저 ──▶ 웹앱 (services/chatbot: FastAPI + React)
               ├──▶ 임베딩·리랭크 모델 서버 (services/model-server)
               └──▶ 생성 서버 (OpenAI 호환 API, 저장소 밖에서 별도 실행)
법령 변경 수집기 (services/monitor) ──▶ 생성 서버
법령 캘린더 (services/law-calendar) ──▶ 정적 사이트 게시

모든 서버는 127.0.0.1에만 열고, 서버마다 전용 토큰으로 인증합니다.
```

#### 질문 하나의 처리 흐름

```
질문
 └─ 임베딩 검색: 튜닝한 Qwen3-Embedding-0.6B → 법률 조문 상위 10개
     └─ 리랭커: Qwen3-Reranker-4B (MLX 4비트) → 상위 3개
         ├─ 하위법령: 시행령·시행규칙 상위 10개 → 같은 리랭커 → 필터 → 최대 2개 첨부
         ├─ (계산 요청이면) 계산 분류 → 입력 검증 → 규칙 기반 계산
         └─ 답변 생성: Qwen3.8-27B (MLX 4비트, 튜닝 없음) → 화면에 스트리밍(SSE)
```

#### 폴더 구조

uv workspace 모노레포입니다. 서비스끼리는 서로 import하지 않고 HTTP로만 통신합니다.

| 경로 | 내용 |
| --- | --- |
| `services/chatbot/` | 웹앱(패키지 `lawbot`)과 화면(`frontend/`, React + TypeScript). 검색·프롬프트 조립·계산기·관리자 API |
| `services/model-server/` | 임베딩·리랭크용 OpenAI 호환 모델 서버 (MLX·sentence-transformers) |
| `services/monitor/` | 법령 변경 수집기 (`law-monitor`) |
| `services/law-calendar/` | 법령 변경 캘린더 API·정적 사이트 (`frontend/`) |
| `services/erp-updates/`, `services/source-hub/` | ERP 자료 피드, 수집원 관리 |
| `packages/lawbot-common/` | 여러 서비스가 함께 쓰는 규칙(`.env` 파서, 포트 검증, 웹앱 ↔ 모델 서버 API 계약) |
| `packages/lawbot-ui/` | 챗봇 관리자 화면과 캘린더가 함께 쓰는 React 컴포넌트 |
| `tools/lawbot-tools/` | 평가·조문 데이터 생성·재색인 도구 |
| `data/` | 조문 CSV, 매니페스트, system 프롬프트, 평가셋 (웹앱이 실행 중에 읽음) |
| `results/` | 기록된 평가 결과 (실행·테스트에는 필요 없음) |
| `deploy/` | 상시 운영용 launchd 템플릿 |

---

### 현재 구성과 지표

| 항목 | 값 |
| --- | --- |
| 법령 범위 | 17개 법률: 근로기준법 등 노동 7개 법률, 소득세법·국세기본법 등 세법, 국민연금·건강보험·고용보험 등 4대보험 법률 (`LAWBOT_PROFILE=v5`) |
| 조문 수 | 법률 1,534개 + 시행령·시행규칙 2,261개 = 3,795개 (삭제 조문 제외, 기준일 2026-11-03, `data/v5/`) |
| 임베딩 | `lawbot-emb-v6` (Qwen3-Embedding-0.6B를 질문-조문 쌍으로 대조학습) |
| 리랭커 | Qwen3-Reranker-4B, MLX 4비트, 튜닝 없음 (후보 10개 → 3개) |
| 답변 모델 | Qwen3.8-27B, MLX 4비트, 튜닝 없음, 간결형 system 프롬프트 |
| 하위법령 첨부 | 최대 2개, 다른 법의 하위법령은 리랭커 점수 0.9 이상일 때만 (검증셋으로 고른 값) |

#### 검색 (v6 임베딩, 2026-11-14)

개발 검증셋 3,606문항을 위 3,795조문에서 운영과 같은 리랭커로 검색한 결과입니다.

| 지표 | 문항 | 결과 |
| --- | ---: | ---: |
| 노동 법률 리랭킹 Recall@3 | 1,110 | 93.87% |
| 노동 하위법령 정답 첨부율 (최대 2개) | 444 | 89.19% |
| 세금·보험 법률 리랭킹 Recall@3 | 867 | 98.73% |
| 세금·보험 하위법령 정답 첨부율 (최대 2개) | 1,185 | 95.27% |

#### 답변 (참고)

| 평가 | 결과 |
| --- | --- |
| 노동 7개 법률 구성의 test 2,075문항 (2026-10-25) | 검색 Recall@3 0.940 · 조문 인용 정확도 0.905 · 범위 밖 거절률 0.96 · 질문당 15.1초 |
| 현재 답변 모델로 검증셋 답변 1,722건 생성 (2026-11-07, 잠정) | 법률 정답 인용 281/300 · 하위법령 정답 인용 273/300 · 범위 밖 거절 68/74 |

첫 줄은 지금보다 좁은 범위(노동 7개 법률 415조문)에서 잰 값입니다. 둘째 줄은 실행 중 코드 버전이 바뀌어 공식 결과에서 뺀 잠정 값입니다.

---

### 설치

#### 요구 사항

- Apple Silicon 맥 (27B 답변 모델은 메모리 32GB 권장)
- [uv](https://docs.astral.sh/uv/) (Python 3.14는 `uv sync`가 자동 설치)
- Node.js 26 (`services/chatbot/frontend/.nvmrc`, 화면 빌드용)
- git 2.44 이상 (필수: 조문 데이터 생성, 법령 변경 수집기, 테스트)

#### 설치 명령

저장소 최상위에서 실행합니다.

```zsh
uv sync                                                      # 모든 서비스·도구 설치
(cd services/chatbot/frontend && npm ci && npm run build)    # 챗봇 화면 빌드 (dist/)
```

압축 파일로 받았다면 먼저 `git init`을 한 번 실행하세요. 웹앱은 피드백·DB 경로가 `.gitignore`에 걸리는지 git으로 확인하고, 걸리지 않으면 질문 원문이 커밋될 수 있다며 실행을 거부합니다. 기본 테스트도 git과 git 저장소가 있어야 통과합니다(수집기·조문 생성 테스트는 임시 git 저장소를 만들어 검증합니다).

화면 코드를 고친 뒤에는 다시 빌드해야 합니다. 빌드 결과가 지금 소스와 다르면 웹앱이 시작을 거부합니다.

#### 모델 준비

모델 파일은 용량이 커서 저장소에 없습니다. `models/` 아래(Git 제외)에 두고 `.env`의 `LAWBOT_SERVE_*`로 지정합니다.

| 모델 | 위치 (기본 설정) | 준비 방법 |
| --- | --- | --- |
| 임베딩 | `models/v6/emb_v6_fp16` | 학습한 sentence-transformers 폴더. 없으면 원본 [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) 폴더로 대신할 수 있습니다(검색 성능은 위 지표보다 낮음). |
| 리랭커 | `models/v4/reranker_4b_mlx_4bit` | 아래 명령으로 원본을 MLX 4비트로 변환 |
| 답변 모델 | 생성 서버가 관리 | 저장소에 없습니다. 이 맥에서 로컬 모델 서버를 띄워 연결합니다. 아래 [답변 모델 연결](#답변-모델-연결)을 보세요. |

```zsh
uv run mlx_lm.convert --hf-path Qwen/Qwen3-Reranker-4B --mlx-path models/v4/reranker_4b_mlx_4bit \
  -q --q-bits 4 --q-group-size 64 --dtype float16
uv run python -m lawbot_model_server.check    # 모델을 올리지 않고 폴더·설정만 점검 (문제가 있으면 FAIL)
```

#### 설정 (`.env`)

```zsh
cp .env.example .env && chmod 600 .env
openssl rand -hex 32    # 모델 서버 토큰과 생성 서버 키를 각각 따로 만듭니다
```

`.env.example`에는 현재 구성(v5 조문, v6 임베딩, 리랭커, 하위법령 첨부)이 이미 들어 있습니다. 아래 값만 채우면 됩니다.

| 변수 | 내용 |
| --- | --- |
| `LAWBOT_USER`, `LAWBOT_PW` | 웹앱 로그인 계정 (필수, 비어 있으면 실행 거부) |
| `LAWBOT_MODEL_SERVER_PORT` | 모델 서버 포트 (1024–65535 중 직접 지정) |
| `LAWBOT_MODEL_SERVER` | `http://127.0.0.1:<모델 서버 포트>` |
| `LAWBOT_MODEL_TOKEN` | 모델 서버 토큰 (웹앱과 모델 서버가 같은 값, 16자 이상) |
| `LAWBOT_LLM_BASE_URL` | 생성 서버 주소 `http://127.0.0.1:<생성 서버 포트>/v1` |
| `LAWBOT_LLM_API_KEY` | 생성 서버 전용 키 (모델 서버 토큰과 다른 값, 16자 이상) |
| `LAWBOT_PORT` | 웹앱 포트 (생략하면 기본값) |

- `.env`는 Git에 올라가지 않습니다. `.env.example`에는 비밀값을 적지 마세요.
- 셸에서 `export`한 값이 `.env`보다 우선합니다. 예: `LAWBOT_RERANKER_ENABLED=0 uv run lawbot-app`
- 웹앱은 시작할 때 설정을 한꺼번에 검사하고, 틀린 값이 있으면 모두 알려 준 뒤 종료합니다(값은 출력하지 않음).

#### 답변 모델 연결

답변은 이 맥에서 띄운 로컬 모델 서버가 만듭니다. 서버는 `/v1/models`와 `/v1/chat/completions`(스트리밍)를 제공하는 OpenAI 호환 형식이어야 합니다. Ollama, LM Studio, llama.cpp 서버, vLLM, `mlx_lm.server` 같은 로컬 서버가 이 형식을 제공합니다. 법령 변경 수집기의 요약도 같은 설정을 씁니다.

| 변수 | 값 |
| --- | --- |
| `LAWBOT_LLM_BASE_URL` | `http://127.0.0.1:<서버 포트>/v1` (`localhost`가 아닌 `127.0.0.1`로 적고 포트를 넣습니다) |
| `LAWBOT_LLM_API_KEY` | 서버에 설정한 키 (16자 이상). 키를 검사하지 않는 서버라도 16자 이상의 값을 넣어야 합니다 |
| `LAWBOT_PRO_MODEL` | 서버의 `/v1/models`에 나오는 모델 id |

- 웹앱은 시작할 때 `/v1/models`에 `LAWBOT_PRO_MODEL`이 있는지 확인하고, 없으면 실행을 거부합니다.
- 서버는 같은 맥에 있어야 합니다. 다른 컴퓨터의 서버에 `http`로 연결하는 설정은 거부합니다(질문이 암호화되지 않은 채 맥 밖으로 나가지 않도록).
- 자동 재시도는 하지 않고, 응답 조각 사이가 `LAWBOT_MODEL_READ_TIMEOUT`(기본 300초)을 넘으면 실패로 처리합니다.
- 위 지표와 system 프롬프트는 Qwen3.8-27B(MLX 4비트) 기준입니다. 다른 모델에서는 조문 인용 형식과 답변 품질이 달라질 수 있습니다.
- 검증한 구성은 저장소 밖에서 따로 운영하는 생성 서버(FastAPI, `mlx-lm` 사용) 하나입니다. 위에 적은 다른 로컬 서버는 같은 형식을 제공하지만 이 저장소에서 연결을 검증하지 않았습니다.

---

### 실행

생성 서버를 먼저 띄운 뒤, 터미널 두 개에서 실행합니다.

```zsh
uv run lawbot-model-server      # 터미널 1: 임베딩·리랭커를 올린 뒤 'ready'
uv run lawbot-app               # 터미널 2: 모델 서버 준비를 기다린 뒤 조문 인덱스를 만들고 시작
```

브라우저에서 `http://127.0.0.1:<LAWBOT_PORT>`로 접속해 로그인합니다. 웹앱은 이 맥에서만 접속할 수 있습니다(주소 `127.0.0.1` 고정).

#### 사용 방법

1. 입력창에 질문을 적고 보냅니다. 예: "수습 기간에도 해고 예고를 해야 하나요?", "3년 일한 직원의 퇴직금을 계산해 주세요. 월급은 300만 원입니다."
2. 답변이 스트리밍으로 표시되고, 끝에 근거 조문이 붙습니다.
3. 오른쪽 조문 패널(휴대폰은 하단 시트)에서 인용한 조문과 검색된 조문 원문을 확인합니다.
4. 화면 아래 측정 줄에서 검색·리랭킹·첫 토큰·완료 시간을 볼 수 있습니다.

#### 점검 명령

```zsh
uv run python -m lawbot.check_deploy --wake    # 조문 데이터·설정·모델 서버·생성 서버 준비 확인
uv run python -m lawbot_tools.versions         # 설치된 패키지 버전·맥 사양
```

#### 선택 기능

| 기능 | 켜는 방법 |
| --- | --- |
| 답변 피드백 (👍·문제 신고) | `LAWBOT_FEEDBACK=1`. 기본은 `feedback/`(Git 제외)에 JSONL로 저장 |
| SQLite DB·관리자 화면 | `uv run lawbot-db init`으로 DB를 만들고 `LAWBOT_DB`를 지정. `LAWBOT_ADMIN_USER`와 `uv run python -m lawbot.auth hash`로 만든 `LAWBOT_ADMIN_PW_HASH`를 설정 |
| 관리자 캘린더 검토 | `LAWBOT_CALENDAR_API_URL`, `LAWBOT_CALENDAR_ADMIN_TOKEN` (캘린더 서비스 `.env`와 같은 토큰) |

#### 다른 서비스

자세한 명령은 저장소의 각 서비스 폴더 `README.md`에 있으며, 제출용 압축본에는 넣지 않았습니다. 아래는 자주 쓰는 명령입니다.

```zsh
# 법령 변경 수집기: services/monitor/.env에 법제처 Open API 인증키(LAW_OC)를 넣은 뒤
uv run law-monitor bootstrap     # 처음 한 번, 기준점 저장
uv run law-monitor daily         # 매일: 수집 → 점검(캘린더 sync·조문 갱신) → 요약

# 법령 캘린더 화면 (개발 서버)
(cd services/law-calendar/frontend && npm ci && npm run dev)
```

---

### 테스트

기본 테스트는 모델 파일, 네트워크, 실제 비밀번호 없이 돌아갑니다. 실제 모델 대신 가짜 모델과 가짜 생성 서버를 넣고, 외부 접속은 막습니다.

```zsh
uv pip install --no-deps -e services/law-calendar -e services/erp-updates -e services/source-hub   # uv sync에 빠진 독립 서비스 3개
uv sync --locked --project services/law-calendar   # 캘린더 서비스 전용 환경 (일일 점검 테스트용)
uv run playwright install chromium   # 브라우저 E2E용, 처음 한 번
(cd services/law-calendar/frontend && npm ci && npm run build)   # 캘린더 화면 빌드 (화면 테스트가 읽음)
uv run pytest                        # 단위·계약·통합·브라우저 E2E(가짜 모델)
uv run ruff check && uv run ruff format --check && uv run pyright
(cd services/chatbot/frontend && npm run typecheck && npm test)
(cd services/law-calendar/frontend && npm run typecheck && npm test)
```

- 일부 테스트는 과거 평가 결과의 사본(`services/chatbot/tests/fixtures/recorded_results/`)을 읽어 채점 규칙이 기록을 그대로 재현하는지 확인합니다.
- 학습·평가 데이터를 입력으로 쓰는 테스트는 그 일부를 추린 사본(`services/chatbot/tests/fixtures/eval_data/`)을 읽습니다. 데이터 자체(행 수, 분할, 기록 수치)를 검사하는 테스트에는 `dataset` 마커가 있고 `data/`를 읽습니다. 학습·평가 데이터가 없는 사본에서는 `uv run pytest -m 'not models and not network and not e2e_live and not dataset'`로 실행하며, 이때 `dataset` 테스트는 실행되지 않습니다.
- 실제 모델을 부르는 테스트(`-m models`, `-m e2e_live`)는 기본 실행에서 빠져 있습니다.
- GitHub Actions가 모든 pull request에서 위 검사를 실행합니다(`.github/workflows/ci.yml`).

---

### 고지

- 베이스 모델(Qwen3-Embedding-0.6B, Qwen3-Reranker-4B, Qwen3.8-27B)은 각 모델의 라이선스를 따릅니다.
- 법령 원문은 저작권법 제7조에 따라 보호받지 않는 저작물입니다. 법령 정보 출처: 법제처 국가법령정보센터(www.law.go.kr). 법령 git 사본은 [legalize-kr](https://github.com/legalize-kr)(원문 공공저작물, 메타데이터 MIT)을 사용합니다.
- 이 챗봇의 답변은 법률 자문이 아닙니다. 구체적인 사안은 고용노동부 고객상담센터(국번 없이 1350), 국세청 상담센터(국번 없이 126)나 공인노무사·세무사와 상담하시기 바랍니다.
- 설계 문서와 평가 기록은 저장소의 `docs/` 폴더에, 서비스별 상세 안내는 각 서비스 폴더의 `README.md`에 있으며, 제출용 압축본에는 넣지 않았습니다.

---

## English

### Overview

Lawbot is a retrieval-augmented generation (RAG) chatbot that answers questions about Korean labor law and income tax / social insurance law, **grounded in statute articles**. A fine-tuned embedding model finds articles close to the question, a reranker picks 3, and the answer model answers using only those articles. Embedding, reranking and answer generation all run locally on a single Apple Silicon Mac, so questions never leave the machine.

The same repository also contains a collector that gathers and summarizes law changes daily, and a public law calendar that shows article changes by effective date.

> This is a project for learning purposes. Answers are informational and do not constitute legal advice.

> [!IMPORTANT]
> **If you received a zip archive**
>
> The submitted archive leaves out part of the training and evaluation data (`data/v4/qa_full_v4.csv`, `data/v5/qa_tax_v5.csv`, `data/oos_eval.csv` and others) and the `docs/` folder and per-service `README.md` files. Running `uv run pytest` as is fails the 33 tests with the `dataset` marker, which check that data itself. Run `git init` once in the unpacked folder, then run the tests with the command below. The install and test steps are in [Installation](#installation) and [Tests](#tests).
>
> ```zsh
> git init
> uv run pytest -m 'not models and not network and not e2e_live and not dataset'
> ```

---

### Features

#### Chatbot (`services/chatbot`)

- **Article-grounded answers**: Every answer names its basis as `law name + article N`. The panel on the right (a bottom sheet on phones) separates the articles actually cited from those only retrieved.
- **Refusal when evidence is missing**: If the retrieved articles cannot support an answer, or the question is out of scope, it says it cannot confirm instead of guessing.
- **Enforcement decrees and rules**: Besides the 3 Act articles, related decree and rule articles are retrieved separately and up to 2 are attached.
- **Calculators**: When a calculation is requested, numbers are extracted from the question and computed by fixed rules, with step-by-step formulas and the governing articles. Missing inputs are asked for.
  - Labor: severance pay, annual leave days, weekly holiday pay, monthly minimum wage, overtime/night/holiday premium pay
  - Tax: medical expense tax credit, year-end settlement for mid-year leavers
- **Streaming UI**: The React UI streams the answer as it is generated and shows search, reranking, first-token and completion times in a stats line.
- **Admin pages (optional)**: Review answer feedback (👍 / problem reports) and promote it to training data, review held law calendar items, browse consultation records.

#### Law change collector (`services/monitor`)

- Checks tracked Acts, decrees, rules, administrative rules and their annexed tables and forms every day, and stores **only what changed** as change events.
- Summarizes change events with the local generation model and automatically refreshes the chatbot's article data.

#### Law change calendar (`services/law-calendar`)

- A public static site (no login, published on Cloudflare Pages) showing which articles change on which effective date.
- Clicking an article shows the old and new text side by side with the changes highlighted. National Tax Service filing deadlines and changes to withholding tables and filing forms appear on the same calendar.
- Only items whose effective date is determined with certainty from the addenda are published automatically; ambiguous items are held for admin review.

#### Supporting services

- `services/erp-updates`: Picks the notices, annexed tables and forms an ERP needs from the collected law copies and exports them as a feed after review.
- `services/source-hub`: Manages registration and change history of law and agency-news sources.

---

### Components

```
Browser ──▶ Web app (services/chatbot: FastAPI + React)
              ├──▶ Embedding/reranking model server (services/model-server)
              └──▶ Generation server (OpenAI-compatible API, run separately outside this repo)
Law change collector (services/monitor) ──▶ Generation server
Law calendar (services/law-calendar) ──▶ static site publishing

Every server listens on 127.0.0.1 only and authenticates with its own token.
```

#### How one question is processed

```
Question
 └─ Embedding search: fine-tuned Qwen3-Embedding-0.6B → top 10 Act articles
     └─ Reranker: Qwen3-Reranker-4B (MLX 4-bit) → top 3
         ├─ Decrees/rules: top 10 → same reranker → filter → attach up to 2
         ├─ (if a calculation is requested) classify → validate inputs → rule-based calculation
         └─ Answer: Qwen3.8-27B (MLX 4-bit, not fine-tuned) → streamed to the UI (SSE)
```

#### Folder layout

A uv workspace monorepo. Services never import each other; they talk only over HTTP.

| Path | Contents |
| --- | --- |
| `services/chatbot/` | Web app (package `lawbot`) and UI (`frontend/`, React + TypeScript): retrieval, prompt assembly, calculators, admin API |
| `services/model-server/` | OpenAI-compatible model server for embedding and reranking (MLX, sentence-transformers) |
| `services/monitor/` | Law change collector (`law-monitor`) |
| `services/law-calendar/` | Law change calendar API and static site (`frontend/`) |
| `services/erp-updates/`, `services/source-hub/` | ERP material feed, source management |
| `packages/lawbot-common/` | Rules shared by several services (`.env` parser, port validation, web app ↔ model server API contract) |
| `packages/lawbot-ui/` | React components shared by the chatbot admin pages and the calendar |
| `tools/lawbot-tools/` | Evaluation, article data generation and reindexing tools |
| `data/` | Article CSVs, manifests, system prompts, evaluation sets (read by the web app at runtime) |
| `results/` | Recorded evaluation results (not needed to run or test) |
| `deploy/` | launchd templates for always-on operation |

---

### Current configuration and results

| Item | Value |
| --- | --- |
| Scope | 17 Acts: 7 labor Acts such as the Labor Standards Act, tax Acts such as the Income Tax Act and Framework Act on National Taxes, and social insurance Acts such as National Pension, Health Insurance and Employment Insurance (`LAWBOT_PROFILE=v5`) |
| Articles | 1,534 Act articles + 2,261 decree/rule articles = 3,795 (deleted articles excluded, as of 2026-11-03, `data/v5/`) |
| Embedding | `lawbot-emb-v6` (Qwen3-Embedding-0.6B trained contrastively on question–article pairs) |
| Reranker | Qwen3-Reranker-4B, MLX 4-bit, not fine-tuned (10 candidates → 3) |
| Answer model | Qwen3.8-27B, MLX 4-bit, not fine-tuned, concise system prompt |
| Decree attachment | Up to 2; decrees of a different Act only when the reranker score is at least 0.9 (chosen on the validation set) |

#### Retrieval (v6 embedding, 2026-11-14)

3,606 development validation questions searched over the 3,795 articles above with the production reranker.

| Metric | Questions | Result |
| --- | ---: | ---: |
| Labor Act reranked Recall@3 | 1,110 | 93.87% |
| Correct labor decree attached (up to 2) | 444 | 89.19% |
| Tax and insurance Act reranked Recall@3 | 867 | 98.73% |
| Correct tax and insurance decree attached (up to 2) | 1,185 | 95.27% |

#### Answers (reference)

| Evaluation | Result |
| --- | --- |
| 2,075 test questions, 7 labor Acts configuration (2026-10-25) | Recall@3 0.940 · citation accuracy 0.905 · out-of-scope refusal 0.96 · 15.1 s per question |
| 1,722 validation answers with the current answer model (2026-11-07, provisional) | correct Act citation 281/300 · correct decree citation 273/300 · out-of-scope refused 68/74 |

The first row was measured on a narrower scope (415 articles of 7 labor Acts). The second is provisional: the code version changed during the run, so it was excluded from the official results.

---

### Installation

#### Requirements

- Apple Silicon Mac (32 GB of memory recommended for the 27B answer model)
- [uv](https://docs.astral.sh/uv/) (`uv sync` installs Python 3.14 automatically)
- Node.js 26 (`services/chatbot/frontend/.nvmrc`, to build the UI)
- git 2.44 or later (required: article data generation, the law change collector, tests)

#### Install

Run from the repository root.

```zsh
uv sync                                                      # install every service and tool
(cd services/chatbot/frontend && npm ci && npm run build)    # build the chatbot UI (dist/)
```

If you received the code as an archive, run `git init` once first. The web app uses git to check that feedback and DB paths are covered by `.gitignore`, and refuses to start otherwise because question text could end up committed. The default tests also need git and a git repository (the collector and article generation tests build temporary git repositories).

Rebuild after changing UI code. If the build does not match the current source, the web app refuses to start.

#### Models

Model files are too large for the repository. Put them under `models/` (ignored by Git) and point to them with `LAWBOT_SERVE_*` in `.env`.

| Model | Location (default) | How to prepare |
| --- | --- | --- |
| Embedding | `models/v6/emb_v6_fp16` | The trained sentence-transformers folder. Without it, the original [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) folder can be used instead (retrieval will be below the results above). |
| Reranker | `models/v4/reranker_4b_mlx_4bit` | Convert the original to MLX 4-bit with the command below |
| Answer model | Managed by the generation server | Not in the repository. Run a local model server on this Mac and connect it; see [Connecting the answer model](#connecting-the-answer-model) below. |

```zsh
uv run mlx_lm.convert --hf-path Qwen/Qwen3-Reranker-4B --mlx-path models/v4/reranker_4b_mlx_4bit \
  -q --q-bits 4 --q-group-size 64 --dtype float16
uv run python -m lawbot_model_server.check    # check folders and settings without loading models (FAIL on problems)
```

#### Settings (`.env`)

```zsh
cp .env.example .env && chmod 600 .env
openssl rand -hex 32    # create the model server token and the generation server key separately
```

`.env.example` already holds the current configuration (v5 articles, v6 embedding, reranker, decree attachment). Fill in only these values.

| Variable | Meaning |
| --- | --- |
| `LAWBOT_USER`, `LAWBOT_PW` | Web app login (required; the app refuses to start if empty) |
| `LAWBOT_MODEL_SERVER_PORT` | Model server port (pick one in 1024–65535) |
| `LAWBOT_MODEL_SERVER` | `http://127.0.0.1:<model server port>` |
| `LAWBOT_MODEL_TOKEN` | Model server token (same value for web app and model server, 16+ characters) |
| `LAWBOT_LLM_BASE_URL` | Generation server address `http://127.0.0.1:<generation server port>/v1` |
| `LAWBOT_LLM_API_KEY` | Generation server key (different from the model server token, 16+ characters) |
| `LAWBOT_PORT` | Web app port (default if omitted) |

- `.env` is never committed. Do not put secrets in `.env.example`.
- Values `export`ed in the shell override `.env`, for example `LAWBOT_RERANKER_ENABLED=0 uv run lawbot-app`.
- The web app validates all settings at startup and reports every wrong value at once before exiting (values are not printed).

#### Connecting the answer model

Answers come from a local model server running on this Mac. The server must offer `/v1/models` and `/v1/chat/completions` (streaming) in the OpenAI-compatible format. Local servers such as Ollama, LM Studio, the llama.cpp server, vLLM and `mlx_lm.server` offer this format. The law change collector's summaries use the same settings.

| Variable | Value |
| --- | --- |
| `LAWBOT_LLM_BASE_URL` | `http://127.0.0.1:<server port>/v1` (write `127.0.0.1`, not `localhost`, and include the port) |
| `LAWBOT_LLM_API_KEY` | The key set on the server (16+ characters). Even a server that does not check keys needs a value of 16+ characters |
| `LAWBOT_PRO_MODEL` | A model id listed by the server's `/v1/models` |

- At startup the web app checks that `/v1/models` lists `LAWBOT_PRO_MODEL` and refuses to start if not.
- The server must be on the same Mac. Settings that connect to a server on another computer over `http` are refused (so questions do not leave the Mac unencrypted).
- There are no automatic retries, and a gap between response chunks longer than `LAWBOT_MODEL_READ_TIMEOUT` (default 300 seconds) is a failure.
- The results above and the system prompt are for Qwen3.8-27B (MLX 4-bit). Citation format and answer quality may differ with other models.
- The verified setup is a single generation server (FastAPI, using `mlx-lm`) run separately outside this repository. The other local servers listed above offer the same format, but connecting them has not been verified in this repository.

---

### Running

Start the generation server first, then run these in two terminals.

```zsh
uv run lawbot-model-server      # terminal 1: loads embedding and reranker, then 'ready'
uv run lawbot-app               # terminal 2: waits for the model server, builds the article index, starts
```

Open `http://127.0.0.1:<LAWBOT_PORT>` in a browser and log in. The web app is reachable only from this Mac (address fixed to `127.0.0.1`).

#### Using it

1. Type a question and send it, for example "Do I have to give notice of dismissal during probation?" or "Calculate severance for an employee who worked 3 years with a monthly salary of 3 million won." (questions are answered in Korean)
2. The answer streams in, ending with the articles it relies on.
3. Check the cited and retrieved article text in the panel on the right (a bottom sheet on phones).
4. The stats line at the bottom shows search, reranking, first-token and completion times.

#### Checks

```zsh
uv run python -m lawbot.check_deploy --wake    # article data, settings, model server and generation server readiness
uv run python -m lawbot_tools.versions         # installed package versions and Mac specs
```

#### Optional features

| Feature | How to enable |
| --- | --- |
| Answer feedback (👍 / problem report) | `LAWBOT_FEEDBACK=1`. Saved as JSONL in `feedback/` (ignored by Git) by default |
| SQLite DB and admin pages | Create the DB with `uv run lawbot-db init` and set `LAWBOT_DB`. Set `LAWBOT_ADMIN_USER` and `LAWBOT_ADMIN_PW_HASH` from `uv run python -m lawbot.auth hash` |
| Admin calendar review | `LAWBOT_CALENDAR_API_URL`, `LAWBOT_CALENDAR_ADMIN_TOKEN` (same token as the calendar service `.env`) |

#### Other services

The full commands are in each service folder's `README.md` (Korean) in the repository; the submitted archive does not include them. Common commands are below.

```zsh
# Law change collector: put the law.go.kr Open API key (LAW_OC) in services/monitor/.env, then
uv run law-monitor bootstrap     # once, saves the baseline
uv run law-monitor daily         # daily: collect → checks (calendar sync, article refresh) → summarize

# Law calendar UI (dev server)
(cd services/law-calendar/frontend && npm ci && npm run dev)
```

---

### Tests

The default tests need no model files, network or real passwords. Fake models and a fake generation server replace the real ones, and outside network access is blocked.

```zsh
uv pip install --no-deps -e services/law-calendar -e services/erp-updates -e services/source-hub   # the 3 standalone services uv sync skips
uv sync --locked --project services/law-calendar   # the calendar service's own environment (daily check test)
uv run playwright install chromium   # for browser E2E, once
(cd services/law-calendar/frontend && npm ci && npm run build)   # build the calendar UI (the UI tests read it)
uv run pytest                        # unit, contract, integration, browser E2E (fake models)
uv run ruff check && uv run ruff format --check && uv run pyright
(cd services/chatbot/frontend && npm run typecheck && npm test)
(cd services/law-calendar/frontend && npm run typecheck && npm test)
```

- Some tests read copies of past evaluation results (`services/chatbot/tests/fixtures/recorded_results/`) to confirm the scoring rules still reproduce them.
- Tests that use the training and evaluation data as input read a trimmed copy (`services/chatbot/tests/fixtures/eval_data/`). Tests that check the data itself (row counts, splits, recorded figures) carry the `dataset` marker and read `data/`. In a copy without the training and evaluation data, run `uv run pytest -m 'not models and not network and not e2e_live and not dataset'`; the `dataset` tests are then not run.
- Tests that call real models (`-m models`, `-m e2e_live`) are excluded from the default run.
- GitHub Actions runs these checks on every pull request (`.github/workflows/ci.yml`).

---

### Notices

- The base models (Qwen3-Embedding-0.6B, Qwen3-Reranker-4B, Qwen3.8-27B) are subject to their own licenses.
- Korean statutes are not protected by copyright (Article 7 of the Korean Copyright Act). Source of law information: Korea Ministry of Government Legislation, National Law Information Center (www.law.go.kr). Law git copies come from [legalize-kr](https://github.com/legalize-kr) (texts are public works, metadata MIT).
- Answers from this chatbot are not legal advice. For a specific case, consult the Ministry of Employment and Labor helpline (1350 in Korea), the National Tax Service helpline (126 in Korea), or a certified labor attorney or tax accountant.
- Design documents and evaluation records are in the repository's `docs/` folder, and per-service guides are in each service folder's `README.md` (both Korean); the submitted archive does not include them.
