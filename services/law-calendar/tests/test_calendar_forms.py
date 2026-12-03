"""Saved attachment changes become dated notifications without inferring legal effect."""

import asyncio
import hashlib
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from law_calendar.export import write_data
from law_calendar.import_failures import list_import_failures
from law_calendar.server import create_app
from law_calendar.sync import synchronize
from test_calendar_sync import scheduled as scheduled
from test_calendar_workflow import workflow as workflow


@pytest.fixture
def form_event(scheduled):
    (database, home, _, parent), state = scheduled
    sides = {}
    for side, text in (('old', '종전 서식 내용'), ('new', '변경된 서식 내용')):
        path = home / f'{side}-form.txt'
        path.write_text(text, encoding='utf-8')
        sides[side] = {'text': path.name, 'version_key': hashlib.sha256(text.encode()).hexdigest()}
    event = {
        'event_id': 'form-change',
        'source': 'lawgo_forms',
        'change_type': 'attachment_changed',
        'detected_at': '2026-11-05T16:30:00+00:00',
        'target': {
            'law_name': '소득세법 시행규칙',
            'item_name': '원천징수이행상황신고서',
            'item_id': '서식 0021-00',
            'kind': '서식',
        },
        'dates': {'effective': '2026-12-01', 'effective_dates': ['2026-12-10']},
        **sides,
        'context': {
            'source_url': 'https://www.law.go.kr/LSW/flDownload.do?flSeq=123',
            'parent_event_id': parent['event_id'],
        },
    }
    path = home / 'form-event.json'

    def save():
        path.write_text(json.dumps(event, ensure_ascii=False), encoding='utf-8')

    save()
    with sqlite3.connect(state) as conn:
        conn.execute(
            'INSERT INTO events VALUES (?,?,?,?,?,?)',
            (event['event_id'], event['source'], event['change_type'], path.name, event['detected_at'], None),
        )
    return database, home, state, event, save


def test_form_changes_use_kst_detection_day_even_with_an_explicit_effective_date(form_event):
    database, home, state, _, _ = form_event
    before = state.read_bytes()
    assert synchronize(database, home)['imported'] == 2
    assert synchronize(database, home)['unchanged'] == 2
    assert state.read_bytes() == before
    with TestClient(create_app(database)) as client:
        items = client.get('/api/form-changes?month=2026-11').json()['items']
        assert len(items) == 1
        assert items[0] == {
            'id': items[0]['id'],
            'date': '2026-11-06',
            'dateBasis': 'detected',
            'lawName': '소득세법 시행규칙',
            'title': '원천징수이행상황신고서',
            'formId': '서식 0021-00',
            'kind': '서식',
            'changeType': 'changed',
            'sourceUrl': 'https://www.law.go.kr/LSW/flDownload.do?flSeq=123',
            'collectedAt': '2026-11-05T16:30:00+00:00',
            'effectiveOn': '2026-12-10',
        }
        assert client.get('/api/form-changes?month=2026-12').json()['items'] == []
        assert client.get('/api/form-changes?month=2026-99').status_code == 422
        assert client.get('/api/law-events?date=2026-11-06').json()['total'] == 0
        assert '2026-11' in client.get('/api/law-calendar/months').json()['months']


@pytest.mark.parametrize('dates', [[], ['2026-12-01', '2027-01-01']])
def test_form_never_inherits_parent_law_date_or_resolves_multiple_dates(form_event, dates):
    database, home, _, event, save = form_event
    event['dates']['effective_dates'] = dates
    save()
    assert synchronize(database, home)['failed'] == 0
    with TestClient(create_app(database)) as client:
        item = client.get('/api/form-changes?month=2026-11').json()['items'][0]
        assert item['date'] == '2026-11-06'
        assert item['dateBasis'] == 'detected'
        assert item['effectiveOn'] is None


def test_form_only_historical_month_is_included_in_static_export(form_event, tmp_path):
    database, home, _, event, save = form_event
    event['detected_at'] = '2024-01-31T16:30:00+00:00'
    save()
    assert synchronize(database, home)['failed'] == 0
    app = create_app(database)
    with TestClient(app) as client:
        assert '2024-02' in client.get('/api/law-calendar/months').json()['months']
        assert client.get('/api/law-events?month=2024-02').json()['items'] == []
    data = tmp_path / 'export'
    asyncio.run(write_data(app, data, 0))
    payload = json.loads((data / 'form-changes/2024-02.json').read_text())
    assert len(payload['items']) == 1
    assert payload['items'][0]['date'] == '2024-02-01'
    assert 'raw_event' not in json.dumps(payload)
    assert 'files_json' not in json.dumps(payload)


def test_managed_collection_without_laws_does_not_import_saved_forms(form_event):
    database, home, state, _, _ = form_event
    with sqlite3.connect(state) as conn:
        conn.execute(
            'UPDATE runs SET summary_json=? WHERE mode=?',
            (json.dumps({'managed': True, 'collectors': {}}), 'normal'),
        )
    assert synchronize(database, home) == {'imported': 0, 'unchanged': 0, 'failed': 0, 'skipped': 0}
    with TestClient(create_app(database)) as client:
        assert client.get('/api/form-changes?month=2026-11').json()['items'] == []


@pytest.mark.parametrize(
    'change,kind,title',
    [
        ('added', '별표', '근로소득 간이세액표'),
        ('removed', '서식', '원천징수영수증'),
    ],
)
def test_new_and_removed_forms_are_distinct_notifications(form_event, change, kind, title):
    database, home, state, event, save = form_event
    event['change_type'] = f'attachment_{change}'
    event['target'].update(kind=kind, item_name=title, item_id='별표 0002-00' if kind == '별표' else '서식 0024-00')
    event['old' if change == 'added' else 'new'] = None
    save()
    with sqlite3.connect(state) as conn:
        conn.execute('UPDATE events SET change_type=? WHERE event_id=?', (event['change_type'], event['event_id']))
    assert synchronize(database, home)['failed'] == 0
    with TestClient(create_app(database)) as client:
        item = client.get('/api/form-changes?month=2026-11').json()['items'][0]
        assert (item['title'], item['kind'], item['changeType']) == (title, kind, change)


@pytest.mark.parametrize('problem', ['hash', 'path', 'url', 'date', 'side'])
def test_invalid_forms_stay_private_are_logged_and_retryable(form_event, problem):
    database, home, _, event, save = form_event
    original = json.loads(json.dumps(event))
    if problem == 'hash':
        event['new']['version_key'] = 'a' * 64
    elif problem == 'path':
        event['new']['text'] = '../private.txt'
    elif problem == 'url':
        event['context']['source_url'] = 'https://example.org/form.pdf'
    elif problem == 'date':
        event['detected_at'] = '2026-11-05T00:00:00'
    else:
        event['old'] = None
    save()
    assert synchronize(database, home)['failed'] == 1
    with TestClient(create_app(database)) as client:
        assert client.get('/api/form-changes?month=2026-11').json()['items'] == []
        # Imported law text may record its own detection; this failed batch is not marked complete.
        assert client.get('/api/law-calendar/status').json()['collectedAt'] != '2026-11-05T06:31:00+09:00'
    failure = list_import_failures(database, 1, 20)['items'][0]
    assert failure['source'] == 'lawgo_forms'
    assert failure['event_id'] == 'form-change'
    event.clear()
    event.update(original)
    save()
    assert synchronize(database, home)['failed'] == 0
    with TestClient(create_app(database)) as client:
        assert len(client.get('/api/form-changes?month=2026-11').json()['items']) == 1


def test_v10_migration_preserves_v9_data_and_creates_exclusive_backup(tmp_path):
    from law_calendar.db import LAW_SCHEMA_V9, SCHEMA, SCHEMA_V2, SCHEMA_V3, migrate

    database = tmp_path / 'calendar.db'
    with sqlite3.connect(database) as conn:
        conn.executescript(SCHEMA + SCHEMA_V2 + SCHEMA_V3 + LAW_SCHEMA_V9 + 'PRAGMA user_version=9;')
        conn.execute('INSERT INTO laws VALUES (?,?)', ('existing', '기존 법령'))
    migrate(database)
    backup = database.with_suffix('.db.pre-v10.backup')
    before = backup.read_bytes()
    with sqlite3.connect(database) as conn:
        assert conn.execute('SELECT * FROM laws').fetchall() == [('existing', '기존 법령')]
        assert conn.execute('SELECT count(*) FROM form_changes').fetchone() == (0,)
        assert conn.execute('PRAGMA user_version').fetchone() == (10,)
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    with sqlite3.connect(backup) as conn:
        assert conn.execute('PRAGMA user_version').fetchone() == (9,)
    migrate(database)
    assert backup.read_bytes() == before
