# 재정경제부·국세청 게시일 수집 보완 (상세 페이지 날짜 전용 예외)

2026-12-11 KST.

## 변경 배경 및 정책 근거

- 기존 원칙은 "상세·본문·첨부 요청 0건"이었으나, 목록에 게시일이 제공되지 않는 게시판에서는 캘린더 피드에 제목만 표시되어 올해·작년·과거 자료를 구분할 수 없었다.
- **정책 예외 범위:** 상세 페이지 요청 0건 원칙을 유지하되, 목록에서 게시일을 제공하지 않는 3개 게시판(`mofe-tax-reform`, `nts-tax-references`, `nts-withholding`)에 한해 **게시일(`published_on`) 추출만 예외**로 허용한다.
  - 확인한 `robots.txt` (2026-12-11): `mofe.go.kr`(`Disallow: /sch/schMain.do`, `/id/qustnr.do`만 차단), `www.nts.go.kr`(`Allow: /`) 모두 상세 페이지 허용.
  - 저장·공개 범위 유지: 상세 페이지 HTML·본문·첨부는 디스크나 DB에 일절 저장하지 않고 메모리에서 `YYYY-MM-DD` 날짜만 파싱한 뒤 즉시 폐기한다.
  - 요청 최소화: DB에 `published_on`이 이미 기록된 게시물은 재조회하지 않고, 미확인 신규 게시물에 한해 1초 간격(`DETAIL_DELAY = 1.0`)으로 1회만 조회한다. 상세 요청이 `robots.txt` 차단·HTTP 오류·형식 변경으로 실패해도 전체 수집을 중단하지 않고 `None`으로 안전하게 남긴다.
- `mofe-publications`(간추린 개정세법)는 목록 HTML(`<ul class="boardType3">` 내 `<span class="date">`)에 이미 게시일이 있어 상세 요청 없이 목록에서 바로 파싱하도록 수정했다.
- 국세청 정적 안내 페이지 4종(`nts-tax-02`, `nts-tax-amendments`, `nts-developer-notices`, `nts-payment-reports`)은 원래 게시일이 없는 안내 페이지이므로 기존과 동일하게 `None`을 유지한다.

## 실응답 검증 (임시 DB, 2026-12-11 KST)

| 수집원 | 1회차 요청 수 | 수집 / 게시일 확인 | 2회차 요청 수 (+1일) | 비고 |
| --- | ---: | ---: | ---: | --- |
| `mofe-publications` | 2 (`robots` + 목록) | 10 / 10 | 2 | 상세 요청 0건 |
| `mofe-tax-reform` | 12 (`robots` + 목록 + 상세 10) | 10 / 10 | 2 | 2회차 캐시 재사용으로 상세 요청 0건 |
| `nts-tax-references` | 12 (`robots` + 목록 + 상세 10) | 10 / 10 | 2 | 2회차 캐시 재사용으로 상세 요청 0건 |
| `nts-withholding` | 12 (`robots` + 목록 + 상세 10) | 10 / 10 | 2 | 2회차 캐시 재사용으로 상세 요청 0건 |

## 자동 검증

- `uv run --frozen --no-sync pytest -c pyproject.toml -q services/source-hub/tests/` — **124 passed** (신규 단위 테스트 5건 포함: 목록 날짜 파싱, 상세 날짜 추출·캐시 재사용·본문 미저장, `robots.txt` 차단 및 HTTP 실패 폴백)
- `uv run --frozen --no-sync ruff check services/source-hub/` 및 `ruff format --check services/source-hub/` — 통과
- `uv run --frozen --no-sync pyright services/source-hub/src/source_hub/materials.py services/source-hub/src/source_hub/mofe.py services/source-hub/src/source_hub/nts.py` — 0 errors, 0 warnings
- 운영 반영·실제 모델 E2E·모델 스모크·품질 평가는 실행하지 않음.
