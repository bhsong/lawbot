# 수집 설정 관리

법령·ERP 수집원 등록과 변경 이력을 관리합니다. 초기 YAML 위에 별도 SQLite 설정을 적용합니다. 검증과 dry-run은 저장소나 외부 사이트를 호출하지 않습니다. 고용노동부 공식 RSS는 아래 수동 명령으로 수집합니다. `law-monitor daily`와 챗봇 조문 자동 갱신은 기존 작업으로 실행됩니다.

## 개발 실행

레포 루트에서 실행합니다. `collector_db`에는 개발 전용으로 새 경로를 지정합니다.

```fish
uv sync --project services/source-hub --locked
set hub uv run --project services/source-hub --frozen source-hub
set collector_db "$PWD/services/source-hub/data/collector.db"
$hub --database $collector_db validate
$hub --database $collector_db dry-run
$hub --database $collector_db set group erp '{"enabled": false}' --version 0 --reason '개발 설정 확인'
$hub --database $collector_db audit
```

`list`와 `dry-run`은 같은 현재 설정을 조회합니다. `set`은 `group`, `agency`, `source`, `law`, `law-part` 단위를 받습니다. 설정 버전이 바뀌면 최신 버전으로 다시 조회합니다. 그룹·기관·출처와 개별 법령 설정이 모두 켜진 범위가 실효 활성입니다. 새 게시판은 관리자 화면 또는 `add`로 등록합니다. 새로 등록하거나 수집 URL·모드·어댑터·파서 버전을 바꾼 수집원은 다시 검증해야 합니다. 초기 등록부에서 실제 URL이 확인되지 않은 항목에는 수집 경로 확인 필요가 표시됩니다.

관리자 화면은 루프백에만 바인딩합니다. `SOURCE_HUB_ADMIN_USER`와 `SOURCE_HUB_ADMIN_PASSWORD`를 비공개 프로세스 환경에 설정하고 아래 명령을 실행합니다. `collector_port`는 개발용 빈 포트입니다.

```fish
$hub --database $collector_db serve --port $collector_port
```

관리자 인증은 이 서비스 전용입니다. 다른 서비스의 SQLite는 설정 DB로 열 수 없습니다. 관리자 화면의 수동 수집·재시도, 스케줄 연동과 일일 알림은 [통합 수집기 계획](../../docs/plans/source-hub-erp-v1.1.md)을 따릅니다.

## 고용노동부 RSS 수동 수집

`moel-rss-lawinfo` 입법·행정예고 채널을 지원합니다. 기본 상태는 OFF입니다. 실행마다 `robots.txt`를 확인하고, 등록된 공식 피드만 요청합니다. 제목·게시일·공식 링크를 내부 DB에 저장합니다. [공식 RSS 안내](https://www.moel.go.kr/site/rss/rssList.do) · [저작권 정책](https://www.moel.go.kr/site/copyright/copyrightList.do)

새 개발용 설정 DB의 예시입니다. 기존 DB에서는 `list`로 조회한 현재 `config_version`을 사용합니다.

```fish
set materials_db "$PWD/services/source-hub/data/materials.db"
$hub --database $collector_db set source moel-rss-lawinfo '{"enabled": true}' --version 0 --reason '공식 RSS 수동 검증'
$hub --database $collector_db collect moel-rss-lawinfo --materials $materials_db
$hub --database $collector_db documents moel-rss-lawinfo --materials $materials_db
$hub --database $collector_db runs moel-rss-lawinfo
```

첫 성공 응답의 `baseline_count`는 시작 시 이미 있던 게시물입니다. 후속 실행에서는 신규와 수정 건수를 표시합니다. 소스·기관·그룹 중 하나라도 OFF이면 `disabled`, 수집 간격이 지나지 않았으면 `not_due`이며 두 경우 모두 외부 요청은 0건입니다. 접근 제한은 `blocked`, 피드 구조 오류는 `error`로 남습니다. 수집 이력과 문서는 OFF 이후에도 조회할 수 있습니다.

### 공식 게시판 목록 대조

게시판 목록도 비교할 때 `--reconcile`을 추가합니다. 소스의 수집 간격과 별도의 목록 대조 간격이 지난 실행에서 최대 2페이지를 읽습니다. 기본 목록 대조 간격은 7일입니다.

```fish
$hub --database $collector_db collect moel-rss-lawinfo --materials $materials_db --reconcile
```

RSS와 목록에서 같은 `bbs_seq`는 한 게시물로 저장합니다. 첫 대조에서 확인한 목록 전용 글은 기준선에 포함합니다. 목록에서 확인한 제목과 게시일은 다음 대조까지 유지합니다. `board_only_count`는 이번 RSS 응답에서 볼 수 없었던 목록 게시물 수입니다. 게시판 읽기나 검증이 실패하면 `partial`과 상세 오류를 출력하고 RSS 자료를 저장합니다. 게시물 상세와 첨부는 요청하지 않습니다.

`moel-rules`(고시·훈령·예규), `moel-interpretations`(행정해석·질의회시)는 공식 목록의 첫 페이지에서 제목·게시일·공식 링크를 수집합니다.

## 재정경제부 수동 수집

`mofe-laws`(법령자료실), `mofe-notice`(고시·공고·지침), `mofe-tax-reform`(입법·행정예고)은 각 공식 목록 첫 쪽을 읽습니다. 각 출처는 기본 OFF입니다. 제목·게시일·공식 링크를 내부 DB에 저장합니다. `mofe-tax-reform`처럼 목록에 예고기간만 있고 게시일이 없는 경우, `robots.txt`가 허용하는 범위에서 게시일이 미확인인 신규 글에 한해 상세 페이지를 1회 조회해 등록일만 추출하고 HTML 본문은 즉시 폐기합니다. [저작권 정책](https://mofe.go.kr/mn/siteguide/drmp.do?menuNo=2030000)

`mofe-publications`는 간추린 개정세법 목록의 연도판 제목·게시일과 공식 상세 링크를 수집합니다(상세 요청 없음). `mofe-qa`(세제 문답자료)는 공식 수집 경로 미확인으로 비활성·수동 검토 상태를 유지합니다.

## 국세청 수동 수집

`nts-notice`, `nts-rules`, `nts-tax-references`, `nts-withholding`, `nts-tools`는 공식 목록 첫 쪽을 읽습니다. `nts-tax-references`, `nts-withholding`처럼 목록에 날짜 열이 없는 게시판은 `robots.txt`가 허용하는 범위에서 게시일이 미확인인 신규 글에 한해 상세 페이지를 1회 조회해 작성일자만 추출하고 HTML 본문은 즉시 폐기합니다. `nts-tax-02`, `nts-tax-amendments`, `nts-developer-notices`는 연말정산 종합 안내에서 해당 자료 제목과 안내 페이지 링크를 기록하며 게시일은 비워 둡니다. 모든 출처는 기본 OFF이고, 저장 범위는 내부 메타데이터입니다. [국세청 저작권 정책](https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?mi=6791&cntntsId=8169) · [연말정산 종합 안내](https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?mi=2304&cntntsId=238938)

`nts-calendar`는 올해와 다음 해 공식 세무일정 표의 원천세·지급명세서·연말정산 기한을 통합 스냅샷에 제공합니다. 확인에 실패하면 마지막 정상 일정과 확인 시각을 사용합니다. `nts-payment-reports`는 지급명세서 제출 안내 링크와 관련 표의 변경 감지용 해시를 기록합니다.

## 홈택스 자료실

홈택스 자료는 ERP 탭의 [홈택스 공식 홈](https://www.hometax.go.kr/)에서 **전체메뉴 → 기타 → 고객센터 → 자료실**로 이동해 확인합니다. 홈택스 수집원은 등록부에서 비활성 상태입니다. [국세청 공식 안내](https://www.nts.go.kr/nts/na/ntt/selectNttInfo.do?mi=2201&nttSn=1350699)

## 기관별 최신 소식 검토와 내보내기

고용노동부·재정경제부·국세청의 검증된 활성 뉴스 수집원은 기본 `auto_metadata` 정책으로 제목·게시일·공식 링크를 다음 스냅샷에 반영합니다. 게시일이 없으면 미확인으로 표시합니다. 수집원별 `manual` 설정, 검토를 지정한 초기 백필, 개인정보가 의심되는 제목은 수동 검토를 사용합니다. 보관 전용 기준선은 최신 목록에 포함될 수 있으며 신규 알림 집계에서 제외합니다.

관리자 화면에서 검토하려면 자료 DB와 공개 파일을 함께 지정합니다. `news_feed`는 캘린더의 `LAWBOT_CALENDAR_NEWS_FEED`에 연결한 공개 파일 경로입니다. 두 서비스가 이 파일에 접근할 수 있게 구성합니다.

```fish
$hub --database $collector_db serve --port $collector_port --materials $materials_db --news-feed $news_feed
```

**공개 검토**에서 수집원과 검토 상태를 고르고 이전 승인판과 현재 수집판의 제목·게시일·공식 링크를 확인합니다. 공개 승인과 새 버전 승인은 확인 창에서 바로 저장할 수 있습니다. 공개 철회에는 사유를 입력합니다. 이어서 **공개 스냅샷 갱신**을 누릅니다. 화면은 내보낸 파일의 일치 여부, 마지막 갱신 시각, 포함된 기관 게시물 수를 표시합니다. 운영 중인 캘린더에서 조회되는지는 그 서비스의 ERP 드로어에서 확인합니다.

### CLI에서 검토하기

`documents`에서 게시물 ID인 `upstream_id`와 현재 판 번호인 `revision_count`를 확인합니다. 공식 출처·공개 이용 조건·개인정보를 검토한 판을 승인하고 공개 파일을 내보냅니다. 공개 파일 경로는 설정 DB와 자료 DB에서 분리합니다.

```fish
$hub --database $collector_db documents moel-rss-lawinfo --materials $materials_db
$hub --database $collector_db review-news moel-rss-lawinfo $post_id $revision approve --materials $materials_db
$hub --database $collector_db export-news --materials $materials_db --out $news_feed
```

수동 검토 수집원의 새 판은 다시 검토합니다. 자동 공개 수집원도 한 번 철회한 게시물은 정정판을 재승인할 때까지 숨깁니다. 철회할 때는 `withdraw`와 `--reason`을 지정한 뒤 같은 공개 파일에 다시 내보냅니다. 수집원 설정을 끄거나 바꿨을 때도 다시 내보내야 조회에 반영됩니다. 파일에는 제목·공식 링크·게시일과 게시판 상태를 제공합니다. 캘린더 서비스는 해당 파일을 읽습니다. [캘린더 설정](../law-calendar/README.md#기관별-최신-소식)

## 통합 일일 실행

`daily`는 하루에 한 번 등록부 설정을 확정하고, 법률·시행령·시행규칙과 행정규칙 수집 → 캘린더 sync → 챗봇 조문 점검 → 아침 요약 → ERP 수집·발행 순서로 실행합니다. 고용노동부·재정경제부의 입법·행정예고 게시판을 포함한 활성 기관 소스도 처리합니다. 기존 스케줄이 실행 중인 운영 환경에서는 전환 전까지 기존 등록을 사용합니다. 명령은 준비된 uv 환경을 사용합니다.

```fish
$hub --database $collector_db daily --root $PWD --monitor-home $monitor_home \
    --erp-data $erp_data --calendar-db $calendar_db --materials $materials_db --out $daily_feed
```

- 설정 버전, 실행 ID, 날짜 및 승인된 공개 자료는 하나의 스냅샷에 기록합니다. 정상 0건, 비활성, 미검증, 주기 미도래, 실패를 구분합니다. 비활성 기관은 자동 수집을 건너뜁니다.
- 법령 그룹, 국가법령정보센터 기관, 또는 법률·시행령·시행규칙 수집원이 OFF여서 공용 법령 소스가 비활성이면 다음 통합 실행부터 Git 갱신과 챗봇 조문 점검을 함께 건너뜁니다. 모든 법령·하위법령을 끈 경우에도 동일합니다. 소스가 활성이고 수집 주기만 미도래했다면 조문 갱신은 계속합니다. 기존 챗봇 데이터는 보존합니다.
- 같은 날 다시 실행하면 공개 스냅샷을 재사용합니다. 파일 발행이 실패하면 기존 공개 파일을 보존하며, 재실행 시 완료된 수집 단계를 재사용합니다. 수집 상태가 일부 실패하거나 잠금이 사용 중이면 종료 코드 2를 반환합니다.
- 당일 승인·철회·정정 사항은 같은 명령에 `--republish`를 추가해 반영합니다. 재발행은 수집 없이 새 해시를 발행합니다. 일일 실행 기록은 설정 DB 옆 `<파일명>.daily/`에 저장됩니다.
- 캘린더에는 같은 `daily_feed`를 지정합니다. 기존 단독 파일의 관리자 갱신은 이 통합 공개 파일과 별개입니다. [캘린더 설정](../law-calendar/README.md#erp-일일-스냅샷)
- 운영 전환용 [launchd 템플릿](deploy/com.lawbot.monitor.plist.example)은 기존과 같은 작업 라벨과 KST 시스템의 06:30을 사용합니다. 운영 승인 뒤 기존 작업을 해제하고 대상 경로와 서비스별 uv 환경을 확인한 뒤 교체합니다.

launchd는 `__ROOT__/deploy/launchd/lawbot-uv`를 시작합니다. 래퍼는 `LAWBOT_UV`에 넣은 `__UV__`의 절대 경로로 uv를 `exec`하며, `daily`의 `--uv`에도 같은 경로를 넘깁니다. uv를 직접 등록하면 Homebrew 재서명 뒤 launchd가 기록한 `ProgramArguments[0]`의 코드 식별 정보와 맞지 않아 `OS_REASON_CODESIGNING`으로 실행이 막힐 수 있습니다.

`brew upgrade` 뒤에는 `launchctl print`가 성공한 경우에만 `needs LWCR`을 확인합니다. 모델 서버가 미사용으로 내려갔다면 [모델 서버를 깨운 뒤](../../docs/operations.md#launchd-모델-사용-기반-기동정지) [운영 절차](../../docs/operations.md#상시-운영과-개발-동시-실행)에 따라 확인합니다.

```zsh
label=com.lawbot.monitor
if ! job_info=$(launchctl print "gui/$(id -u)/$label"); then
  printf '%s: 미등록 또는 상태 조회 실패\n' "$label" >&2
elif printf '%s\n' "$job_info" | grep -Fq 'needs LWCR'; then
  printf '%s: needs LWCR 표시 있음\n' "$label" >&2
else
  printf '%s: 등록됨, needs LWCR 표시 없음\n' "$label"
fi
```

## ERP 일일 이메일

`email-digest`는 캘린더에 설정한 같은 공개 파일을 읽습니다. `--database`에는 `daily`와 동일한 등록부 경로를 지정해 공개 갱신과 발송이 겹치지 않게 합니다. `--outbox`는 다른 서비스 DB와 분리된 전송 기록 경로입니다. `--monitor-home`을 주면 같은 실행에서 생성한 아침 Qwen 요약을 대조합니다. 기존 Markdown에 적힌 점검 결과나 내부 경로는 이메일에 포함되지 않습니다.

비공개 설정 JSON은 소유자만 읽고 쓸 수 있게 저장합니다. `erp_page`는 HTTPS 공개 ERP 탭 URL입니다. `enabled`와 `model_enabled`의 기본값은 각각 `false`입니다. `send_at_kst`는 기본 `07:30`, `send_unchanged`는 기본 `true`, `item_limit`은 절당 기본 20건입니다. 실발송에는 `sender`와 `recipients`가 필요하며, `recipients`에는 수신자 별칭과 이메일 주소를 매핑합니다. OAuth 클라이언트 ID·시크릿과 갱신 토큰은 비공개 실행 환경의 `ERP_GMAIL_CLIENT_ID`, `ERP_GMAIL_CLIENT_SECRET`, `ERP_GMAIL_REFRESH_TOKEN`에 설정합니다. 토큰은 `gmail.send` 권한으로 발급합니다. 선택적인 새 ERP 자료 보강에는 생성 서버 주소(`/v1` 포함)와 전용 토큰을 `LAWBOT_LLM_BASE_URL`, `LAWBOT_LLM_API_KEY`로 전달합니다. 외부 HTTPS API는 `LAWBOT_LLM_ALLOW_EXTERNAL=1`로 명시적으로 허용해야 합니다. 준비 확인은 인증된 `GET <LAWBOT_LLM_BASE_URL>/models`에서 해당 모델 id와 양의 정수 `max_concurrent`를 확인합니다. 생성은 생각을 끈 `POST <LAWBOT_LLM_BASE_URL>/chat/completions`를 사용하며, 준비 확인 실패 또는 실행 전후 구성 변경 시 보강을 적용하지 않습니다. [Gmail 발송 권한](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send)

```fish
$hub --database $collector_db email-digest --snapshot $daily_feed --outbox $email_outbox \
    --settings $email_settings --monitor-home $monitor_home --preview
```

미리보기는 메일이나 모델 요청을 보내지 않습니다. 운영 승인 뒤 스케줄러에서 같은 명령을 `--preview` 없이 실행합니다. KST 설정 시각 이전은 `not_due`, 당일 공개 스냅샷을 기다리는 동안은 `awaiting_snapshot`입니다. 당일 부분 수집본은 실패 상태를 포함하며, 이전 날짜 스냅샷은 당일 자료로 발송하지 않습니다. 스케줄러가 재호출하면 확실한 일시 실패는 최소 10분 간격으로 총 3회까지 시도합니다. Gmail `accepted`는 발송 API 수락을 뜻합니다. `unknown`과 공개 파일 교체 후 `awaiting_review`는 자동 재발송 없이 확인 대상으로 남습니다. 작업을 되돌릴 때는 발송을 비활성화하고 중복 방지를 위해 아웃박스를 보존합니다.
