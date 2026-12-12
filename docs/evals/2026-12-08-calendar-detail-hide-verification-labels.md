# 캘린더 상세 다이얼로그 검증 상태 문구 삭제 검증

[보관된 계획](../archives/calendar-detail-hide-verification-labels.md)

- 변경: 공용 `ChangeView`(공개 캘린더 상세 다이얼로그, 챗봇 관리자 캘린더 상세)에서 상태 줄(`change.status`, 예: "시행일 자동 확인 · 비교 미확인")과 "저장 원문 비교 · 시행 전후 효력 미검증" 경고 줄을 지웠다. 이어서 목록 항목(날짜 아래 목록 `EventList`, 모바일 날짜 시트 `DateSheet`)의 상태 표시도 지웠다(↗ 표시는 유지). 요약 끝의 "· 시행일 자동 확인"은 사용자 결정으로 유지했다. 저장 원문이 없을 때의 "비교 불가 · 저장된 원문이 없습니다."와 비교 영역 접근성 이름은 유지했다.
- 라이선스 확인: 요구 사항은 출처 표시와 라이선스 링크·`licenses.txt`이며 두 문구는 해당하지 않는다(2026-11-05 계획에서 정한 화면 안내).
- 실행 환경: 클라우드 컨테이너(Linux). 루트 의존성(torch) 설치 실패로 저장소 전체 기본 테스트는 CI에서 확인한다. 캘린더 대역 E2E는 playwright 1.63.0(CI는 1.64.1).

## Red → Green

| 단계 | 명령 | 결과 |
| --- | --- | --- |
| Red | `npx vitest run ../../../packages/lawbot-ui/src/ChangeView.test.tsx` (`services/law-calendar/frontend`, 두 문구 부재 검사로 변경) | 1개 실패, 9개 통과 |
| Green | 같은 명령 (구현 후) | 10개 통과 |
| Red (목록) | `npm test` (`EventList` 상태 부재 검사 추가, 날짜 시트 테스트에서 상태 `시행 예시` 부재 검사) | 3개 실패: 추가한 2개와, 실패한 날짜 시트 테스트 직후에 도는 `opens a tax-only date`. 변경 전 코드·테스트에서는 64개 모두 통과 |
| Green (목록) | 같은 명령 (구현 후) | 65개 통과 |

## 결과

| 층 | 명령 | 결과 |
| --- | --- | --- |
| 단위 (캘린더 프런트엔드) | `npm run typecheck && npm test && npm run build` | typecheck 통과, 65개 통과, 빌드 통과 |
| 단위 (챗봇 프런트엔드) | `npm run typecheck && npm test && npm run build` | typecheck 통과, 58개 통과, 빌드 통과 |
| 단위·통합·대역 E2E (캘린더) | `pytest services/law-calendar/tests` | 323개 통과 |
| 저장소 전체 기본 테스트 | CI `uv run pytest` | PR CI에서 확인 |
| 실제 모델 E2E·모델 스모크·평가 | — | 실행 안 함(모델 호출 없는 변경) |
