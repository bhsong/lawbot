"""Client for the Ministry of Government Legislation Open API.

- Law body: DRF/lawService.do?target=law&MST=<law MST>&type=JSON -> amendment text, reasons, basic info, appended-table units (text)
- Administrative rule detail: DRF/lawService.do?target=admrul&ID=<rule serial>&type=JSON -> the same structure + attachments
- Attachments: LSW/flDownload.do?flSeq=… (fetched without OC)
Within one run the same MST or serial is fetched once (bodies are several MB).
"""

import httpx

from law_monitor.utils.http import HttpClient, HttpError

BASE = 'https://www.law.go.kr'
SERVICE = f'{BASE}/DRF/lawService.do'
OFFICIAL_HOSTS = frozenset(('www.law.go.kr', 'law.go.kr'))
MAGIC = {'pdf': (b'%PDF',), 'hwp': (b'\xd0\xcf\x11\xe0', b'PK\x03\x04')}  # HWP 5(OLE)·HWPX(zip)


class LawGoError(RuntimeError):
    pass


def require_official_url(url: httpx.URL) -> None:
    if url.scheme != 'https' or url.host not in OFFICIAL_HOSTS or url.port is not None or url.userinfo:
        raise HttpError('법제처 공식 HTTPS 호스트만 요청할 수 있습니다')


class LawGoClient:
    """Client for the law.go.kr Open API (law body and administrative rule detail), with a per-run cache."""

    def __init__(self, oc: str, http: HttpClient | None = None):
        self.oc = oc
        self.http = http or HttpClient()
        self._cache: dict[tuple[str, str], dict] = {}

    def law_body(self, mst: str) -> dict:
        """Whole law body response ({'법령': {...}})."""
        return self._service('law', 'MST', str(mst), required='기본정보')

    def admrule_detail(self, serial: str) -> dict:
        """Whole administrative rule detail response ({'AdmRulService': {...}})."""
        return self._service('admrul', 'ID', str(serial), required='행정규칙기본정보')

    def _service(self, target: str, key: str, value: str, *, required: str) -> dict:
        cache_key = (target, value)
        if cache_key not in self._cache:
            params = {'OC': self.oc, 'target': target, key: value, 'type': 'JSON'}
            try:
                resp = self.http.get(SERVICE, params, validate_url=require_official_url)
                data = resp.json()
            except HttpError as e:
                raise LawGoError(f'법제처 {target} {key}={value} 조회 실패: {e}') from None
            except ValueError:
                raise LawGoError(f'법제처 {target} {key}={value}: JSON이 아닌 응답') from None
            root = data.get(next(iter(data))) if isinstance(data, dict) and len(data) == 1 else None
            if not isinstance(root, dict) or required not in root:
                raise LawGoError(f'법제처 {target} {key}={value}: 예상한 응답 형식이 아닙니다')
            self._cache[cache_key] = data
        return self._cache[cache_key]

    def download(self, link: str, kind: str) -> bytes:
        """``kind``: 'pdf' | 'hwp'. Fails when the content is not in that format (an error HTML page, etc.)."""
        try:
            url = httpx.URL(BASE).join(link)
            data = self.http.get(str(url), validate_url=require_official_url).content
        except httpx.InvalidURL:
            raise LawGoError('법제처 첨부 URL 형식이 잘못되었습니다') from None
        except HttpError as e:
            raise LawGoError(f'첨부 파일 받기 실패: {e}') from None
        if not data.startswith(MAGIC[kind]):
            raise LawGoError(f'받은 파일이 {kind.upper()}가 아닙니다')
        return data


def root(body: dict | None) -> dict:
    return body[next(iter(body))] if body else {}


def joined(value) -> str | None:
    """Join nested line lists such as 개정문내용 and 제개정이유내용 into one string."""
    lines = list(flat(value))
    return '\n'.join(lines).strip() or None


def flat(value):
    if value is None:
        return
    if isinstance(value, list):
        for v in value:
            yield from flat(v)
    else:
        yield str(value)
