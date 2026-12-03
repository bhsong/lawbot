"""Retired ERP entry, preserved feeds and news on the calendar; local synthetic data only."""

import datetime
import json

import pytest
from playwright.sync_api import expect

import calendar_ui_support as support
from lawbot_common.erp_daily import replace_file, seal
from test_calendar_api import dataset as dataset
from test_calendar_erp import FEED, ITEM
from test_calendar_news import snapshot

pytest_plugins = ['calendar_test_fixtures']
pytestmark = [pytest.mark.e2e_stub, pytest.mark.usefixtures('calendar_network')]
KST = datetime.timezone(datetime.timedelta(hours=9))
SHA = 'c1b533d6' + '0' * 56


@pytest.fixture
def feed(tmp_path):
    current = {**ITEM, 'effectiveFrom': '2000-01-01'}
    upcoming = {
        **ITEM,
        'id': 'item-2',
        'sourceKey': 'INS-03',
        'title': '[예시] 2999년도 가상 요율',
        'effectiveFrom': '2999-01-01',
    }
    form = {
        **ITEM,
        'id': 'item-3',
        'sourceKey': 'TAX-01',
        'kind': 'form',
        'title': '[예시] 가상 간이세액표',
        'lawName': '[예시] 가상법',
        'article': '별표 2',
        'effectiveFrom': None,
        'asOf': '2026-10-01',
        'excerpt': None,
        'attachments': [{**ITEM['attachments'][0], 'sha256': SHA, 'bytes': 397806}],
    }
    history = [
        *FEED['history'],
        {
            'itemId': 'item-3',
            'sourceKey': 'TAX-01',
            'title': form['title'],
            'at': '2026-11-12T20:01:00+09:00',
            'action': 'attached',
            'origin': 'file sha256:c1b533d60000',
        },
    ]
    path = tmp_path / 'erp_calendar_public.json'
    path.write_text(json.dumps({**FEED, 'items': [current, upcoming, form], 'history': history}), encoding='utf-8')
    return path


def test_retired_erp_entry_preserves_feeds_and_calendar(dataset, feed, tmp_path, calendar_page, request):
    page = calendar_page
    with support.serve(tmp_path, development=False, database=dataset, erp_feed=feed) as (url, log):
        try:
            page.goto(url + '/#erp')
            expect(page).to_have_url(url + '/')
            expect(page.get_by_role('tab', name='ERP 자료')).to_have_count(0)
            expect(page.get_by_role('heading', level=1, name='법령 변경 캘린더')).to_be_visible()
            expect(page.get_by_role('grid')).to_be_visible()
            expect(page.get_by_role('heading', name='[예시] 가상 연금 상한액')).to_have_count(0)
            saved = page.request.get(url + '/data/erp-updates.json').json()
            assert len(saved['items']) == 3
            assert len(saved['history']) == 2
            form = next(item for item in saved['items'] if item['sourceKey'] == 'TAX-01')
            assert form['attachments'][0]['sha256'] == SHA
            assert form['attachments'][0]['bytes'] == 397806
            page.set_viewport_size({'width': 390, 'height': 844})
            assert page.evaluate('document.documentElement.scrollWidth') <= 390
        finally:
            support.keep_on_failure(request, log, page)


def test_missing_erp_feed_does_not_add_errors_to_calendar(dataset, tmp_path, calendar_page, request):
    page = calendar_page
    with support.serve(tmp_path, development=False, database=dataset) as (url, log):
        try:
            page.goto(url + '/#erp')
            expect(page.get_by_role('grid')).to_be_visible()
            expect(page.get_by_text('ERP 자료가 아직 준비되지 않았습니다.')).to_have_count(0)
            assert page.request.get(url + '/data/erp-updates.json').json()['state'] == 'missing'
            page.get_by_role('button', name='홈택스', exact=True).click()
            panel = page.get_by_role('dialog', name='홈택스 최신 소식')
            expect(panel.get_by_role('link', name='홈택스 누리집 열기')).to_have_attribute(
                'href', 'https://www.hometax.go.kr/'
            )
            expect(panel.get_by_text('전체메뉴 → 기타 → 고객센터 → 자료실')).to_be_visible()
            panel.get_by_role('button', name='닫기').click()
            expect(page.get_by_role('heading', level=1, name='법령 변경 캘린더')).to_be_visible()
        finally:
            support.keep_on_failure(request, log, page)


def test_erp_reads_exported_daily_snapshot_and_falls_back_when_stale(dataset, tmp_path, calendar_page, request):
    page = calendar_page
    path = tmp_path / 'daily.json'
    stamp = '2026-11-13T06:30:00+09:00'
    today = datetime.datetime.now(KST).date()
    opened_at = datetime.datetime.combine(today, datetime.time(), tzinfo=KST)
    expires = max(opened_at, datetime.datetime.now(KST)) + datetime.timedelta(hours=1)
    page.clock.set_fixed_time(opened_at)
    saved = seal(
        {
            'schemaVersion': 1,
            'dayKst': '2026-11-13',
            'cutoffAt': stamp,
            'runId': 'daily-fixture',
            'configVersion': 0,
            'configHash': 'a' * 64,
            'status': 'ok',
            'sources': [],
            'changes': [],
            'feeds': {
                'erp': {'state': 'ok', **{k: v for k, v in FEED.items() if k != 'schemaVersion'}},
                'rules': {
                    'schemaVersion': 2,
                    'generatedAt': stamp,
                    'rules': [
                        {
                            'ruleId': ITEM['sourceKey'],
                            'sourceKey': ITEM['sourceKey'],
                            'title': '가상 미등록 적용 기준',
                            'scopes': [],
                        }
                    ],
                },
                'news': {
                    'moel': {
                        'agency': 'moel',
                        'officialHome': 'https://www.moel.go.kr/',
                        'state': 'ok',
                        'boards': [
                            {
                                'name': '가상 공지',
                                'status': 'ok',
                                'lastSuccessAt': stamp,
                                'staleAfter': expires.isoformat(),
                            }
                        ],
                        'items': [],
                    }
                },
            },
        }
    )
    replace_file(path, saved)
    with support.serve(tmp_path, development=False, database=dataset, daily_feed=path) as (url, log):
        try:
            page.goto(url + '/#erp')
            expect(page.get_by_role('grid')).to_be_visible()
            expect(page.get_by_role('tab', name='ERP 자료')).to_have_count(0)
            expect(page.get_by_role('heading', name='현행 기준 확인 필요')).to_have_count(0)
            with page.expect_response(lambda response: response.url.endswith('/data/erp-news/moel.json')):
                page.get_by_role('button', name='고용노동부', exact=True).click()
            expect(page.get_by_role('heading', name='고용노동부 최신 소식')).to_be_visible()
            expect(page.get_by_text('가상 공지 · 정상')).to_be_visible()
            assert page.request.get(f'{url}/data/erp-updates.json').json()['items'] == saved['feeds']['erp']['items']
            assert (
                page.request.get(f'{url}/data/erp-rules/{today}.json').json()['rules']
                == saved['feeds']['rules']['rules']
            )
            assert (
                page.request.get(f'{url}/data/erp-news/moel.json').json()['state']
                == saved['feeds']['news']['moel']['state']
            )
            expect(page.get_by_text('ERP 적용 기준 갱신이 지연', exact=False)).to_have_count(0)

            late = today + datetime.timedelta(days=2)
            # A mixed-age deployment can list a file that is genuinely missing.
            (tmp_path / 'site/data/erp-rules' / f'{late}.json').unlink()
            page.clock.set_fixed_time(datetime.datetime.combine(late, datetime.time(), tzinfo=KST))
            page.reload()
            missing = page.request.get(f'{url}/data/erp-rules/{late}.json')
            assert missing.status == 404
            assert missing.text() == (tmp_path / 'site/404.html').read_text(encoding='utf-8')
            assert page.request.get(f'{url}/data/erp-rules/{late - datetime.timedelta(days=1)}.json').ok
            expect(page.get_by_role('grid')).to_be_visible()
            page.get_by_role('button', name='고용노동부', exact=True).click()
            expect(page.get_by_text('가상 공지 · 수집 지연')).to_be_visible()
        finally:
            support.keep_on_failure(request, log, page)


def test_hidden_erp_keeps_current_and_future_rules_in_export(dataset, feed, tmp_path, calendar_page, request):
    page = calendar_page
    rules = tmp_path / 'rules.json'
    mark = {'at': '2000-01-01T00:00:00+09:00', 'decision': 'confirmed'}

    def edition(name, start, text):
        return {
            'version': {
                'ruleVersionId': name,
                'sourceRevisionId': 1,
                'effectiveFrom': start,
                'appliesFrom': start,
                'evidenceKind': 'final_notice',
                'evidenceUrl': 'https://www.law.go.kr/행정규칙/' + name,
                'valueText': text,
            },
            'reviews': [mark],
        }

    rules.write_text(
        json.dumps(
            {
                'schemaVersion': 2,
                'generatedAt': mark['at'],
                'rules': [
                    {
                        'ruleId': 'INS-01',
                        'sourceKey': 'INS-01',
                        'title': '가상 보험 기준',
                        'scopes': [
                            {
                                'scopeId': 'standard',
                                'scope': '일반 가입자',
                                'applicability': 'insurance_month',
                                'editions': [
                                    edition('current', '2000-01-01', '가상 현행 기준'),
                                    edition('next', '2999-01-01', '가상 예정 기준'),
                                    edition('later', '2999-07-01', '가상 추가 변경'),
                                ],
                            }
                        ],
                    }
                ],
            }
        )
    )
    with support.serve(tmp_path, development=False, database=dataset, erp_feed=feed, rules_feed=rules) as (url, log):
        try:
            page.set_viewport_size({'width': 390, 'height': 844})
            page.goto(url + '/#erp')
            today = datetime.datetime.now(KST).date()
            payload = page.request.get(f'{url}/data/erp-rules/{today}.json').json()
            scope = payload['rules'][0]['scopes'][0]
            assert scope['currentVersion']['ruleVersionId'] == 'current'
            assert [version['ruleVersionId'] for version in scope['scheduledChanges']] == ['next', 'later']
            expect(page.get_by_role('article', name='가상 보험 기준')).to_have_count(0)
            assert page.evaluate('document.documentElement.scrollWidth') <= 390
            expect(page.get_by_role('heading', level=1, name='법령 변경 캘린더')).to_be_visible()
        finally:
            support.keep_on_failure(request, log, page)


def test_agency_news_overlays_calendar_and_supports_mouse_keyboard_and_touch(
    dataset, tmp_path, calendar_pages, request
):
    page = calendar_pages(viewport={'width': 1280, 'height': 850})
    news_feed = tmp_path / 'agency-news.json'
    news = snapshot()
    news['agencies']['moel'] = {
        'boards': [{'name': '공지', 'status': 'partial', 'lastSuccessAt': None}],
        'items': [
            {
                'id': 'news-1',
                'title': '검토된 공지',
                'board': '공지',
                'publishedOn': None,
                'officialUrl': 'https://www.moel.go.kr/news/notice/noticeView.do?bbs_seq=123',
            }
        ],
    }
    news_feed.write_text(json.dumps(news))
    with support.serve(tmp_path, development=False, database=dataset, news_feed=news_feed) as (url, log):
        try:
            page.goto(url + '/#erp')
            requests = []
            page.on('request', lambda http_request: requests.append(http_request.url))
            width = page.get_by_role('main').bounding_box()['width']
            button = page.get_by_role('button', name='고용노동부', exact=True)
            button.hover()
            panel = page.get_by_role('dialog', name='고용노동부 최신 소식')
            link = panel.get_by_role('link', name='검토된 공지 원문 열기')
            expect(link).to_have_attribute('href', news['agencies']['moel']['items'][0]['officialUrl'])
            expect(panel.get_by_text('게시일 미확인', exact=False)).to_be_visible()
            expect(panel.get_by_text('공지 · 일부 수집 실패')).to_be_visible()
            expect(panel.get_by_text('출처: 고용노동부 (https://www.moel.go.kr/)')).to_be_visible()
            expect(panel.get_by_role('link', name='고용노동부 저작권정책')).to_have_attribute(
                'href', 'https://www.moel.go.kr/site/copyright/copyrightList.do'
            )
            link.hover()
            expect(panel).to_be_visible()
            assert page.get_by_role('main').bounding_box()['width'] == width
            assert requests and all(path.startswith(url + '/') for path in requests)

            page.get_by_role('heading', level=1, name='법령 변경 캘린더').click()
            expect(panel).to_have_count(0)
            page.get_by_role('button', name='국가법령정보센터', exact=True).focus()
            page.keyboard.press('Tab')
            expect(button).to_be_focused()
            expect(panel).to_be_visible()
            page.keyboard.press('Enter')
            expect(panel.get_by_role('button', name='닫기')).to_be_focused()
            page.keyboard.press('Escape')
            expect(panel).to_have_count(0)
            expect(button).to_be_focused()

            touch = calendar_pages(viewport={'width': 390, 'height': 844}, has_touch=True, reduced_motion='reduce')
            touch.goto(url + '/#erp')
            touch.get_by_role('button', name='홈택스', exact=True).tap()
            home = touch.get_by_role('dialog', name='홈택스 최신 소식')
            expect(home.get_by_text('전체메뉴 → 기타 → 고객센터 → 자료실')).to_be_visible()
            expect(home.get_by_role('link', name='홈택스 누리집 열기')).to_have_attribute(
                'href', 'https://www.hometax.go.kr/'
            )
            assert touch.evaluate('document.documentElement.scrollWidth') <= 390
            assert home.evaluate('(element) => getComputedStyle(element).transitionDuration') == '0s'
            home.get_by_role('button', name='닫기').tap()
            expect(home).to_have_count(0)
        finally:
            support.keep_on_failure(request, log, page)


def test_agency_news_groups_items_by_board_in_snapshot_order(dataset, tmp_path, calendar_pages, request):
    page = calendar_pages(viewport={'width': 1280, 'height': 850})
    news_feed = tmp_path / 'agency-news.json'
    news = snapshot()
    news['agencies']['nts'] = {
        'boards': [
            {'name': '국세청 고시', 'status': 'ok', 'lastSuccessAt': None},
            {'name': '공지사항', 'status': 'ok', 'lastSuccessAt': None},
        ],
        'items': [
            {
                'id': f'news-{index}',
                'title': title,
                'board': board,
                'publishedOn': published,
                'officialUrl': f'https://www.nts.go.kr/nts/na/ntt/selectNttInfo.do?nttSn={index}',
            }
            for index, (title, board, published) in enumerate(
                [
                    ('새 공지', '공지사항', '2026-11-13'),
                    ('지난 공지', '공지사항', '2026-11-01'),
                    ('고시 개정', '국세청 고시', None),
                ]
            )
        ],
    }
    news_feed.write_text(json.dumps(news))
    with support.serve(tmp_path, development=False, database=dataset, news_feed=news_feed) as (url, log):
        try:
            page.goto(url + '/#erp')
            page.get_by_role('button', name='국세청', exact=True).click()
            panel = page.get_by_role('dialog', name='국세청 최신 소식')
            expect(panel.get_by_role('heading', level=3)).to_have_text(['국세청 고시', '공지사항'])
            notices = panel.get_by_role('region', name='공지사항 소식')
            expect(notices.get_by_role('listitem').locator('strong')).to_have_text(['새 공지', '지난 공지'])
            expect(panel.get_by_role('region', name='국세청 고시 소식').get_by_text('게시일 미확인')).to_be_visible()
            expect(panel.get_by_text('게시판별 최신 최대 10건', exact=False)).to_be_visible()
        finally:
            support.keep_on_failure(request, log, page)
