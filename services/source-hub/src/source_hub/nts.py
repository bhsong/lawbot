"""Collect private metadata from reviewed public National Tax Service pages."""

import hashlib
import re
from dataclasses import replace
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from time import sleep

from lawbot_common.tax_schedule import NTS_SCHEDULE_PATH, year_path
from source_hub import collector, materials, robots, tax_schedule
from source_hub.collector import FetchError
from source_hub.materials import Article
from source_hub.moel import read_response
from source_hub.store import KST, Registry

HOST = 'https://www.nts.go.kr'
DETAIL_DELAY = 1.0
LIST = '/nts/na/ntt/selectNttList.do'
DETAIL = '/nts/na/ntt/selectNttInfo.do'
GUIDE = '/nts/cm/cntnts/cntntsView.do?mi=2304&cntntsId=238938'
BOARDS = {
    'nts-notice': (2207, 1011),
    'nts-rules': (2205, 1120),
    'nts-tax-references': (2306, 30014),
    'nts-withholding': (2425, 30013),
    'nts-tools': (2544, 1099),
}
DETAIL_DATE_BOARDS = frozenset({'nts-tax-references', 'nts-withholding'})
GUIDE_TOPICS = {
    'nts-tax-02': '신고안내(책자)',
    'nts-tax-amendments': '개정세법 요약',
    'nts-developer-notices': '프로그램 개발자 설명회',
}
CHANNELS = {
    **{key: f'{LIST}?bbsId={board}&mi={menu}' for key, (menu, board) in BOARDS.items()},
    **dict.fromkeys(GUIDE_TOPICS, GUIDE),
    'nts-calendar': NTS_SCHEDULE_PATH,
    'nts-payment-reports': tax_schedule.PAYMENT_PATH,
}


class BoardParser(HTMLParser):
    """Parse a National Tax Service board list page into articles."""

    def __init__(self, menu: int):
        super().__init__()
        self.menu = menu
        self.tables = 0
        self.in_wrapper = False
        self.in_table = self.in_body = self.in_row = False
        self.cell = ''
        self.post_id = self.title = ''
        self.posted: list[str] = []
        self.articles: dict[str, Article] = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'div' and 'bbs_ListA' in (values.get('class') or '').split():
            self.in_wrapper = True
        elif tag == 'table' and self.in_wrapper:
            self.in_table = True
            self.tables += 1
        elif tag == 'tbody' and self.in_table:
            self.in_body = True
        elif tag == 'tr' and self.in_body:
            self.in_row = True
            self.post_id, self.title, self.posted = '', '', []
        elif tag == 'td' and self.in_row:
            self.cell = values.get('data-table') or ''
        elif tag == 'a' and self.in_row and self.cell == 'subject':
            if 'nttInfoBtn' in (values.get('class') or '').split():
                if self.post_id:
                    raise ValueError('Multiple post identifiers in a row')
                self.post_id = values.get('data-id') or ''
                self.title = ' '.join((values.get('title') or '').split())

    def handle_data(self, data):
        if self.in_row and self.cell == 'date':
            self.posted.append(data)

    def handle_endtag(self, tag):
        if tag == 'td':
            self.cell = ''
        elif tag == 'tr' and self.in_row:
            self.in_row = False
            if not re.fullmatch(r'[0-9]{1,16}', self.post_id) or not 1 <= len(self.title) <= 500:
                raise ValueError('Incomplete NTS board row')
            posted = ''.join(self.posted).strip()
            if posted and not re.fullmatch(r'\d{4}\.\d{2}\.\d{2}\.?', posted):
                raise ValueError('Unexpected NTS date format')
            published = date.fromisoformat(posted.rstrip('.').replace('.', '-')).isoformat() if posted else None
            link = f'{HOST}{DETAIL}?mi={self.menu}&nttSn={self.post_id}'
            article = Article(self.post_id, self.title, link, published, None)
            if self.articles.setdefault(self.post_id, article) != article:
                raise ValueError('Conflicting NTS board rows')
        elif tag == 'tbody':
            self.in_body = False
        elif tag == 'table' and self.in_table:
            self.in_table = self.in_wrapper = False


def parse_board(data: bytes, menu: int) -> list[Article]:
    parser = BoardParser(menu)
    parser.feed(data.decode('utf-8-sig'))
    parser.close()
    if parser.tables != 1 or parser.in_table or parser.in_row or not 1 <= len(parser.articles) <= 30:
        raise ValueError('Unexpected NTS board or empty page')
    return list(parser.articles.values())


class GuideParser(HTMLParser):
    """Parse the attachment links of a National Tax Service guide page into articles."""

    def __init__(self, topic: str):
        super().__init__()
        self.topic = topic
        self.depth = 0
        self.label: list[str] | None = None
        self.articles: dict[str, Article] = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'div':
            if self.depth:
                self.depth += 1
            elif 'totalWrap' in (values.get('class') or '').split():
                self.depth = 1
        elif tag == 'a' and self.depth:
            if (values.get('href') or '').startswith('/comm/nttFileDownload.do?fileKey='):
                self.label = []

    def handle_data(self, data):
        if self.label is not None:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == 'div' and self.depth:
            self.depth -= 1
        elif tag == 'a' and self.label is not None:
            title = ' '.join(''.join(self.label).split())
            self.label = None
            if self.topic in title and 1 <= len(title) <= 500:
                post_id = hashlib.sha256(title.encode()).hexdigest()[:32]
                self.articles[post_id] = Article(post_id, title, HOST + GUIDE, None, None)


def _parse_dot_date(text: str) -> str | None:
    raw = text.strip()
    if not re.fullmatch(r'\d{4}\.\d{2}\.\d{2}\.?', raw):
        return None
    try:
        return date.fromisoformat(raw.rstrip('.').replace('.', '-')).isoformat()
    except ValueError:
        return None


class DetailDateParser(HTMLParser):
    """Extract only the published date from an NTS detail page; body HTML is discarded."""

    def __init__(self):
        super().__init__()
        self.view_depth = 0
        self.list_depth = 0
        self.in_item = False
        self.in_label = False
        self.label: list[str] = []
        self.value: list[str] = []
        self.published: str | None = None

    def handle_starttag(self, tag, attrs):
        if self.published is not None:
            return
        values = dict(attrs)
        classes = (values.get('class') or '').split()
        if tag == 'div':
            if self.view_depth:
                self.view_depth += 1
            elif 'bbs_ViewA' in classes:
                self.view_depth = 1
        elif self.view_depth and tag == 'ul':
            if self.list_depth:
                self.list_depth += 1
            elif 'bbsV_data' in classes:
                self.list_depth = 1
        elif self.list_depth == 1 and tag == 'li':
            self.in_item = True
            self.in_label = False
            self.label, self.value = [], []
        elif self.in_item and tag == 'strong':
            self.in_label = True

    def handle_data(self, data):
        if not self.in_item:
            return
        if self.in_label:
            self.label.append(data)
        else:
            self.value.append(data)

    def handle_endtag(self, tag):
        if tag == 'strong' and self.in_label:
            self.in_label = False
        elif tag == 'li' and self.in_item:
            self.in_item = False
            if self.published is None and ''.join(self.label).strip() == '작성일자':
                self.published = _parse_dot_date(''.join(self.value))
        elif tag == 'ul' and self.list_depth:
            self.list_depth -= 1
        elif tag == 'div' and self.view_depth:
            self.view_depth -= 1


def parse_detail_date(data: bytes) -> str | None:
    parser = DetailDateParser()
    parser.feed(data.decode('utf-8-sig', errors='replace'))
    parser.close()
    return parser.published


def _fill_detail_dates(
    articles: list[Article],
    rules: list[str],
    database: Path,
    source_id: str,
) -> list[Article]:
    """Fetch published_on once for undated board posts, discarding the detail HTML immediately."""
    if all(article.published_on is not None for article in articles):
        return articles
    known = materials.known_published_dates(database, source_id)
    updated: list[Article] = []
    for article in articles:
        if article.published_on is not None:
            updated.append(article)
            continue
        if cached := known.get(article.upstream_id):
            updated.append(replace(article, published_on=cached))
            continue
        if not article.canonical_url.startswith(HOST + '/'):
            updated.append(article)
            continue
        detail_path = article.canonical_url.removeprefix(HOST)
        if robots.access_failure(rules, detail_path):
            updated.append(article)
            continue
        sleep(DETAIL_DELAY)
        try:
            # Extract published_on only; discard the detail HTML bytes without storing them.
            published = parse_detail_date(read_response(article.canonical_url, {'text/html'}, 2_097_152))
        except FetchError:
            published = None
        updated.append(replace(article, published_on=published) if published else article)
    return updated


def parse_guide(data: bytes, source_id: str) -> list[Article]:
    parser = GuideParser(GUIDE_TOPICS[source_id])
    parser.feed(data.decode('utf-8-sig'))
    parser.close()
    if parser.depth or not 1 <= len(parser.articles) <= 20:
        raise ValueError('No confirmed document label on the NTS guide')
    return list(parser.articles.values())


def collect(
    registry: Registry,
    database: Path,
    source_id: str,
    *,
    now: datetime | None = None,
    reconcile: bool = False,
    plan: dict | None = None,
) -> dict:
    """Collect one National Tax Service board or guide page, checking robots.txt first."""
    path = CHANNELS[source_id]
    source, version, outcome = collector.source_plan(registry, source_id, 'nts', 'html', HOST + path, plan=plan)
    if source is None:
        return {'outcome': outcome}

    def read_rules() -> list[str]:
        try:
            return read_response(HOST + '/robots.txt', {'text/plain'}, 512_000).decode('utf-8-sig').splitlines()
        except (FetchError, UnicodeError) as exc:
            raise FetchError('robots_unavailable') from exc

    def get(rules: list[str], target: str) -> bytes:
        if error := robots.access_failure(rules, target):
            raise FetchError(error)
        return read_response(HOST + target, {'text/html'}, 2_097_152)

    def read_articles(rules: list[str]) -> list[Article]:
        if source_id == 'nts-calendar':
            year = (now or datetime.now(KST)).astimezone(KST).year
            current = tax_schedule.parse_year(get(rules, year_path(year)), year)
            if not current:
                raise ValueError('Missing current NTS schedule')
            sleep(1)
            following = tax_schedule.parse_year(get(rules, year_path(year + 1)), year + 1)
            return current + following
        data = get(rules, path)
        if source_id == 'nts-payment-reports':
            return tax_schedule.payment_guide(data)
        if source_id in BOARDS:
            articles = parse_board(data, BOARDS[source_id][0])
            if source_id in DETAIL_DATE_BOARDS:
                return _fill_detail_dates(articles, rules, database, source_id)
            return articles
        return parse_guide(data, source_id)

    return collector.collect(
        registry,
        database,
        source,
        version,
        read_rules=read_rules,
        read_articles=read_articles,
        invalid_source='invalid_board',
        now=now,
        kst_days=plan is not None,
    )
