# 조문 패널의 `<img>` 태그 표시 수정 검증 (2026-12-14)

- 계획: [docs/archives/article-img-tags.md](../archives/article-img-tags.md)의 A(화면 표시만 고침).
- 변경: `services/chatbot/frontend/src/components/SourcesView.tsx`의 본문 그리기. 법제처 `flDownload.do?flSeq=<숫자>` 이미지는 새 탭 링크 `[이미지: 원문 보기]`, 그 밖의 `<img>`는 `[이미지]`, 짝 없는 `</img>`는 지움. 인용 강조는 원래 본문 위치를 쓰고, 강조 경계가 태그 안이면 태그 전체를 강조에 넣는다.
- 데이터 CSV, 생성기, 임베딩·리랭커·답변 프롬프트 입력은 바꾸지 않았다.
- 환경: 클라우드 컨테이너(Linux, root, git 2.43.0). torch와 Playwright 브라우저 내려받기 호스트가 막혀 있어 `uv sync --no-install-package torch`와 미리 설치된 브라우저를 썼다.

## Red → Green

| 테스트 | 변경 전 | 변경 후 |
| --- | --- | --- |
| 단위 `SourcesView.test.tsx` 새 4건(법제처 링크, 다른 주소·`</img>`, 태그 앞뒤·걸친 강조, 태그 안에서 끝나는 강조) | 4건 실패(태그가 글자로 보임) | 통과 |
| 대역 E2E `test_e2e_stub.py::test_article_panel_shows_image_tags_as_original_image_links`(합성 조문 CSV, 로그인 → 질문 → 조문 패널) | 실패: 카드에 `<img src=…>` 글자가 보임 | 통과 |

대역 E2E Red는 변경 전 `SourcesView.tsx`로 화면을 빌드해 실행했다. 합성 조문 CSV를 쓰는 기존 `definition_stack`은 같은 준비 코드를 쓰도록 `article_stack`으로 묶었고, 그 테스트도 통과했다.

## 전체 검사 (마지막 코드 변경 뒤)

| 검사 | 결과 |
| --- | --- |
| 기본 테스트 `uv run pytest -m 'not models and not network and not e2e_live'` | 3,092 통과, 10 실패, 1 수집 오류. 모두 이 컨테이너의 환경 문제: git 2.43(`test_build_articles` 7), root 권한(`test_mon_summary` 2), 프로세스 타이밍(`test_model_hours_script` 1), torch 없음(`test_ms_embeddings` 수집 오류) |
| ruff check · format | 통과 |
| pyright | torch import 1건 외 오류 없음 |
| 챗봇 화면 typecheck · test · build | 통과 · 62 통과 · 통과 |
| 캘린더 화면 typecheck · test · build | 통과 · 65 통과 · 통과 |
| 실제 모델 E2E · 모델 스모크 · 품질 평가 | 실행 안 함(모델 입력이 바뀌지 않음) |
