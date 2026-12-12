"""Tests for collecting Ministry of Employment and Labor RSS feeds."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from http.client import IncompleteRead
from pathlib import Path

import pytest

from source_hub import cli, moel
from source_hub.config import load
from source_hub.store import Registry

SOURCE = 'moel-rss-lawinfo'
HOST = 'https://www.moel.go.kr'
FEED = HOST + '/rss/lawinfo.do'
ROBOTS = HOST + '/robots.txt'
NOW = datetime(2026, 11, 13, 12, tzinfo=UTC)


def feed(*items):
    entries = ''.join(
        f'<item><title>{title}</title><link>{url}</link><dc:date>2026-11-13T01:02:03Z</dc:date>'
        '<description>Source text</description></item>'
        for title, url in items
    )
    return f'<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>{entries}</channel></rss>'.encode()


def item(title, upstream='20261100123'):
    return title, HOST + f'/info/lawinfo/lawmaking/view.do?bbs_seq={upstream}'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    registry = Registry(load(), tmp_path / 'registry.db')
    database = tmp_path / 'materials.db'
    calls = []
    bodies = {ROBOTS: b'User-agent: *\nDisallow: /portal/', FEED: feed(item('기준 공지'))}

    def get(url, media, limit):
        calls.append(url)
        result = bodies[url]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(moel, 'read_response', get)
    return registry, database, calls, bodies


def setting(registry, kind, target, enabled):
    return registry.patch(
        kind,
        target,
        {'enabled': enabled},
        actor='operator',
        reason='test',
        version=registry.snapshot()['config_version'],
    )


def test_daily_plan_runs_on_the_next_kst_day_even_before_24_hours(setup):
    registry, database, calls, _ = setup
    setting(registry, 'source', SOURCE, True)
    prior = NOW.replace(hour=21, minute=40)
    assert moel.collect(registry, database, SOURCE, now=prior)['outcome'] == 'ok'
    next_day_earlier = prior + timedelta(hours=23, minutes=51)
    assert moel.collect(registry, database, SOURCE, now=next_day_earlier)['outcome'] == 'not_due'
    assert moel.collect(registry, database, SOURCE, now=next_day_earlier, plan=registry.snapshot())['outcome'] == 'ok'
    assert calls == [ROBOTS, FEED, ROBOTS, FEED]


def test_collect_and_disable_at_each_level(setup):
    registry, database, calls, bodies = setup
    assert moel.collect(registry, database, SOURCE, now=NOW)['outcome'] == 'disabled'
    assert calls == [] and not database.exists()
    setting(registry, 'source', SOURCE, True)
    baseline = moel.collect(registry, database, SOURCE, now=NOW)
    assert baseline | {'run_id': None} == {
        'outcome': 'ok',
        'run_id': None,
        'baseline_count': 1,
        'new_count': 0,
        'modified_count': 0,
    }
    assert calls == [ROBOTS, FEED]
    assert moel.collect(registry, database, SOURCE, now=NOW + timedelta(minutes=1))['outcome'] == 'not_due'
    assert calls == [ROBOTS, FEED]
    for kind, target in [('group', 'erp'), ('agency', 'moel'), ('source', SOURCE)]:
        setting(registry, kind, target, False)
        assert moel.collect(registry, database, SOURCE, now=NOW + timedelta(days=1))['outcome'] == 'disabled'
        setting(registry, kind, target, True)
    assert calls == [ROBOTS, FEED]
    bodies[FEED] = feed(item('정정 공지'), item('신규 공지', '20261100124'), item('정정 공지'))
    changed = moel.collect(registry, database, SOURCE, now=NOW + timedelta(days=1))
    assert (changed['new_count'], changed['modified_count']) == (1, 1)
    unchanged = moel.collect(registry, database, SOURCE, now=NOW + timedelta(days=2))
    assert (unchanged['new_count'], unchanged['modified_count']) == (0, 0)
    documents = {record['upstream_id']: record for record in moel.documents(database, SOURCE)}
    assert documents['20261100123']['title'] == '정정 공지'
    assert documents['20261100123']['published_on'] == '2026-11-13'
    assert documents['20261100123']['revision_count'] == 2
    assert documents['20261100124']['event_type'] == 'new_post'
    assert 'Source text' not in json.dumps(documents)
    assert [row['config_version'] for row in registry.runs(SOURCE)] == [7, 7, 1]


@pytest.mark.parametrize(
    'robots',
    [
        b'User-agent: *\nDisallow: /rss/*',
        b'User-agent: *\nDisallow: /rss/lawinfo.do$',
        b'User-agent: *\nDisallow: /rss/%6cawinfo.do$',
        b'User-agent: LawbotSourceHub\nDisallow: /rss/*\nUser-agent: *\nAllow: /',
        b'<html>error</html>',
        b'',
    ],
)
def test_robots_denial_or_unverified_document_stops_before_feed(setup, robots):
    registry, database, calls, bodies = setup
    setting(registry, 'source', SOURCE, True)
    bodies[ROBOTS] = robots
    assert moel.collect(registry, database, SOURCE, now=NOW)['outcome'] == 'blocked'
    assert calls == [ROBOTS]
    assert registry.runs(SOURCE)[0]['outcome'] == 'blocked'
    assert moel.documents(database, SOURCE) == []


@pytest.mark.parametrize(
    'invalid_feed',
    [
        b'<!DOCTYPE rss [<!ENTITY title "notice">]><rss><channel /></rss>',
        b'<html>error</html>',
        b'<rss><channel><item><title>No link</title></item></channel></rss>',
        feed(('Outside', 'https://external.example/article?bbs_seq=123')),
    ],
)
def test_bad_feed_is_an_error_and_keeps_last_success(setup, invalid_feed):
    registry, database, _, bodies = setup
    setting(registry, 'source', SOURCE, True)
    moel.collect(registry, database, SOURCE, now=NOW)
    before = moel.documents(database, SOURCE)
    bodies[FEED] = invalid_feed
    assert moel.collect(registry, database, SOURCE, now=NOW + timedelta(days=1))['outcome'] == 'error'
    assert moel.documents(database, SOURCE) == before
    assert [row['outcome'] for row in registry.runs(SOURCE)] == ['error', 'ok']


def test_unapproved_official_host_path_is_never_requested(setup):
    registry, database, calls, _ = setup
    registry.patch(
        'source',
        SOURCE,
        {'source_url': HOST + '/unreviewed', 'enabled': True},
        actor='operator',
        reason='test',
        version=0,
    )
    assert moel.collect(registry, database, SOURCE, now=NOW)['outcome'] == 'unverified'
    assert calls == [] and not database.exists()


def test_cli_collect_and_list_documents(setup, capsys):
    registry, database, _, _ = setup
    setting(registry, 'source', SOURCE, True)
    args = ['--database', str(registry.database)]
    material = ['--materials', str(database)]
    assert cli.main([*args, 'collect', SOURCE, *material]) == 0
    assert json.loads(capsys.readouterr().out)['outcome'] == 'ok'
    assert cli.main([*args, 'documents', SOURCE, *material]) == 0
    assert json.loads(capsys.readouterr().out)[0]['title'] == '기준 공지'


def test_materials_cannot_overwrite_registry(setup):
    registry, _, calls, _ = setup
    setting(registry, 'source', SOURCE, True)
    with pytest.raises(ValueError, match='자료 DB'):
        moel.collect(registry, Path(registry.database), SOURCE, now=NOW)
    assert calls == []


def test_success_log_is_recovered_without_refetch_after_a_write_failure(setup, monkeypatch):
    registry, database, calls, _ = setup
    setting(registry, 'source', SOURCE, True)
    record_run = registry.record_run

    def unavailable(run):
        raise sqlite3.OperationalError('fixture write failure')

    monkeypatch.setattr(registry, 'record_run', unavailable)
    with pytest.raises(sqlite3.OperationalError):
        moel.collect(registry, database, SOURCE, now=NOW)
    assert registry.runs(SOURCE) == []
    assert moel.documents(database, SOURCE)[0]['revision_count'] == 1
    monkeypatch.setattr(registry, 'record_run', record_run)
    assert moel.collect(registry, database, SOURCE, now=NOW + timedelta(minutes=1))['outcome'] == 'not_due'
    assert [row['outcome'] for row in registry.runs(SOURCE)] == ['ok']
    assert calls == [ROBOTS, FEED]


def test_redirect_handler_declines_official_and_unrelated_targets():
    redirect = moel.NoRedirect()
    for target in (HOST + '/different', 'https://external.example/resource'):
        assert redirect.redirect_request(moel.Request(FEED), None, 302, 'Found', {'location': target}, target) is None


def test_allow_uses_most_specific_rule(setup):
    registry, database, calls, bodies = setup
    setting(registry, 'source', SOURCE, True)
    bodies[ROBOTS] = b'User-agent: *\nDisallow: /rss/*\nAllow: /rss/lawinfo.do$'
    assert moel.collect(registry, database, SOURCE, now=NOW)['outcome'] == 'ok'
    assert calls == [ROBOTS, FEED]


@pytest.mark.parametrize('chunked', [True, False])
def test_incomplete_http_read_is_recorded(tmp_path, monkeypatch, chunked):
    from email.message import Message

    registry = Registry(load(), tmp_path / 'registry.db')
    database = tmp_path / 'materials.db'
    setting(registry, 'source', SOURCE, True)

    class Response:
        status = 200

        def __init__(self, url):
            self.url = url
            self.headers = Message()
            self.headers['Content-Type'] = 'text/plain' if url == ROBOTS else 'text/xml'
            if url == FEED and not chunked:
                self.headers['Content-Length'] = '700'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, limit):
            if self.url == ROBOTS:
                return b'User-agent: *\nDisallow: /portal/'
            if chunked:
                raise IncompleteRead(b'<rss>')
            return feed(item('잘린 응답'))

    class Opener:
        def open(self, request, timeout):
            return Response(request.full_url)

    monkeypatch.setattr(moel, 'build_opener', lambda *_: Opener())
    assert moel.collect(registry, database, SOURCE, now=NOW)['outcome'] == 'error'
    assert registry.runs(SOURCE)[0]['error'] == 'incomplete_response'
    assert moel.documents(database, SOURCE) == []
