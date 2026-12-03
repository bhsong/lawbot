"""Existing monitor form events reach static desktop and mobile date lists."""

import datetime

import pytest
from playwright.sync_api import expect

import calendar_ui_support as support
from law_calendar.sync import synchronize
from test_calendar_forms import form_event as form_event
from test_calendar_sync import scheduled as scheduled
from test_calendar_workflow import workflow as workflow

pytest_plugins = ['calendar_test_fixtures']
pytestmark = [pytest.mark.e2e_stub, pytest.mark.usefixtures('calendar_network')]


@pytest.mark.parametrize('width', [320, 390, 768, 1440])
def test_form_only_date_shows_detected_changes_and_keeps_mobile_history(form_event, tmp_path, calendar_pages, width):
    database, home, _, _, _ = form_event
    assert synchronize(database, home)['failed'] == 0
    page = calendar_pages(viewport={'width': width, 'height': 900}, has_touch=width < 701)
    page.clock.install(time=datetime.datetime(2026, 11, 5, tzinfo=datetime.UTC))
    with support.serve(tmp_path, development=False, database=database) as (url, _):
        page.goto(url)
        day = page.get_by_role('button', name='2026년 11월 6일, 시행 0건, 서식 변경 1건', exact=True)
        expect(day).to_contain_text('서식 1')
        day.click()
        panel = page.get_by_role('dialog', name='2026년 11월 6일') if width < 701 else page.get_by_role('main')
        forms = panel.get_by_role('region', name='간이세액표·신고 서식 변경 1건')
        expect(forms.get_by_text('원천징수이행상황신고서', exact=True)).to_be_visible()
        expect(forms).to_contain_text('감지일 기준 · 2026년 11월 6일 · 시행일 2026년 12월 10일')
        expect(forms.get_by_role('link', name='공식 원문')).to_have_attribute(
            'href', 'https://www.law.go.kr/LSW/flDownload.do?flSeq=123'
        )
        assert forms.evaluate('(el) => el.scrollWidth <= el.clientWidth')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        if width < 701:
            page.go_back()
            expect(panel).not_to_be_visible()
            expect(day).to_be_focused()
            page.go_forward()
            expect(forms).to_be_visible()
            page.keyboard.press('Escape')
            expect(panel).not_to_be_visible()
            expect(day).to_be_focused()
        page.get_by_role('button', name='다음 달').click()
        expect(page.get_by_role('heading', name='2026년 12월', exact=True)).to_be_visible()
        expect(page.get_by_role('button', name='2026년 12월 10일, 시행 0건', exact=True)).not_to_contain_text('서식')
