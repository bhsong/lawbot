# launchd 작업을 셸 래퍼로 실행

[구현 검증 기록](../evals/2026-11-29-launchd-uv-wrapper.md)

## 문제

2026-11-29 06:30 daily(`com.lawbot.monitor`)가 실행되지 않았다. launchd 상태는 `job state = spawn failed`, `last exit reason = OS_REASON_CODESIGNING`, 속성 `needs LWCR update`였다. `/opt/homebrew/bin/uv`의 ctime이 2026-11-28 08:48(같은 분에 Homebrew가 omp를 업그레이드)로 바뀌었고, 작업은 그 전인 11-13에 등록됐다. launchd가 등록 때 기록한 `ProgramArguments[0]`의 코드 식별 정보와 바뀐 uv가 맞지 않아 실행을 막은 것으로 본다. 07:28에 작업을 다시 등록(bootout → bootstrap)하자 표시가 사라졌고 수동 실행은 성공했다.

`/bin/sh` 스크립트를 실행하는 작업(`com.lawbot.model-hours`, `local.qwen27b`)에는 LWCR 표시가 없다. uv를 직접 실행하는 작업은 `com.lawbot.monitor`, `com.lawbot.web`, `com.lawbot.model-server` 세 개다.

## 변경

- 새 래퍼 `deploy/launchd/lawbot-uv`(POSIX sh): `LAWBOT_UV`가 `/`로 시작하는 실행 가능한 일반 파일일 때만 `exec "$LAWBOT_UV" "$@"`를 실행한다. 그 외에는 stderr에 오류를 쓰고 1로 종료한다. `exec`라서 PID·신호·종료 코드는 지금과 같다.
- 템플릿 세 개(`deploy/launchd/com.lawbot.web.plist.example`, `deploy/launchd/com.lawbot.model-server.plist.example`, `services/source-hub/deploy/com.lawbot.monitor.plist.example`)의 `ProgramArguments[0]`을 `__PROD_DIR__/deploy/launchd/lawbot-uv`(monitor는 `__ROOT__/…`)로 바꾸고, `EnvironmentVariables`에 `LAWBOT_UV=__UV__`를 넣는다. 나머지 인자, 라벨, 로그, KeepAlive·RunAtLoad·ThrottleInterval·예약 시각은 그대로 둔다. monitor의 `--uv __UV__` 인자도 그대로다(launchd가 직접 실행하지 않음).
- launchd는 계속 등록·예약·재시작을 맡는다. 등록·해제·재시작 명령은 바뀌지 않는다.
- `docs/operations.md`, `services/source-hub/README.md`: 설치 설명과 원인, Homebrew 업그레이드 뒤 작업별로 `launchctl print` 성공을 확인한 후 그 출력에서 `needs LWCR`을 검사하는 방법.

## 완료 기준

- 테스트: 세 템플릿을 자리표시 치환 후 plist로 읽었을 때 첫 인자가 래퍼이고, `LAWBOT_UV`가 uv 자리표시이며, 나머지 인자가 이전과 같다. 래퍼는 `PATH`에 uv가 없어도 지정된 실행 파일에 인자를 그대로(공백 포함) 넘기고 PID와 종료 코드를 유지한다. 미설정·빈 값·상대 경로·디렉터리·실행 불가 파일은 실행하지 않고 오류로 종료한다. 래퍼는 실행 권한이 있다.
- 기본 테스트 전체, Ruff, Pyright 통과.

## 운영 반영

운영 시간 안, :00·:30과 06:20–06:50을 피해서 한다. 기존 plist 세 개를 접근이 제한된 위치에 백업하고 템플릿으로 다시 만든 뒤(`plutil -lint`), monitor는 bootout → bootstrap(실행 안 함), model-server와 web은 bootout → bootstrap(모델 서버 먼저, 웹앱은 모델 준비 뒤 기동). 확인: 세 작업의 `launchctl print` 성공 및 LWCR 표시 없음, model-server·web running, `check_deploy` 통과, 웹 `/` 200, model-hours `status`. 다음 06:30 daily를 읽기 전용으로 점검한다. 버전은 Z 자리(v6.8.3).

### 롤백

`deploy/launchd/lawbot-uv`가 없는 커밋으로 되돌릴 때는 `com.lawbot.web`, `com.lawbot.model-server`, `com.lawbot.monitor`의 등록을 해제하고 변경 전 plist 세 개를 복원하거나 롤백 대상 커밋의 템플릿으로 다시 만든 뒤 작업을 재등록한다. [운영 롤백 절차](../operations.md#launchd-uv-래퍼-도입-전-커밋으로-롤백)를 따른다. 백업은 배포 확인 직후 삭제하지 않고, 후속 배포에서 이 롤백 경로가 더 이상 필요하지 않을 때까지 보관한다.
