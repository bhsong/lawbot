"""Read the approved news snapshot and approved calendar promulgations."""

import json
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pydantic import ValidationError

from law_calendar.db import read_database
from lawbot_common.erp_news import (
    HOMETAX_HOME,
    SNAPSHOT_MAX_BYTES,
    Agency,
    NewsItem,
    NewsSnapshot,
    latest,
    official_url,
)

KST = timezone(timedelta(hours=9))
HOME = {
    'lawgo': 'https://www.law.go.kr/',
    'moel': 'https://www.moel.go.kr/',
    'mofe': 'https://mofe.go.kr/',
    'nts': 'https://www.nts.go.kr/',
    'hometax': HOMETAX_HOME,
}


def law_news(database: Path, names: list[str], as_of: date | None = None) -> tuple[list[NewsItem], str | None]:
    """Return recent law change news for the given law names and the collection time."""
    with read_database(database) as conn:
        conn.execute('BEGIN')
        stamp = conn.execute('SELECT collected_at FROM collection_status WHERE id=1').fetchone()
        rows = conn.execute(
            """SELECT e.id,l.name,e.promulgated_on,e.source_url,
                 (SELECT CASE WHEN COUNT(*)=COUNT(effective_on)
                         AND MIN(effective_on)=MAX(effective_on)
                         THEN MIN(effective_on) END
                  FROM public_changes WHERE event_id=e.id
                    HAVING COUNT(*)=(SELECT COUNT(*) FROM article_changes WHERE event_id=e.id)) AS effective_on
               FROM change_events e JOIN laws l ON l.id=e.law_id
               WHERE e.promulgated_on <= ?
                 AND e.promulgated_on = date(e.promulgated_on)
                 AND l.name IN (SELECT value FROM json_each(?))
                 AND EXISTS (SELECT 1 FROM public_changes WHERE event_id=e.id)
               ORDER BY e.promulgated_on DESC, e.id DESC""",
            ((as_of or datetime.now(KST).date()).isoformat(), json.dumps(names)),
        ).fetchall()
    items = [
        NewsItem(
            id=row['id'],
            title=f'{row["name"]} 개정',
            board='추적 법령 공포',
            publishedOn=date.fromisoformat(row['promulgated_on']),
            officialUrl=row['source_url'],
            effectiveOn=date.fromisoformat(row['effective_on']) if row['effective_on'] else None,
        )
        for row in rows
        if official_url(row['source_url'], 'lawgo')
    ]
    return items, stamp[0] if stamp else None


def filter_law_news(database: Path, entry: dict) -> dict:
    """Keep only captured events that still have at least one public calendar change."""
    items = entry.get('items', [])
    if not items:
        return entry
    ids = json.dumps([item['id'] for item in items])
    with read_database(database) as conn:
        approved = {
            row[0]
            for row in conn.execute(
                'SELECT value FROM json_each(?) WHERE EXISTS (SELECT 1 FROM public_changes WHERE event_id=value)',
                (ids,),
            )
        }
    return entry | {'items': [item for item in items if item['id'] in approved]}


def response(
    database: Path,
    file: Path | None,
    agency: Agency,
    limit: int,
    *,
    now: datetime | None = None,
    use_law_feed: bool = True,
) -> dict:
    """Return the news response for an agency from the snapshot file, with the file's state."""
    result = {'agency': agency, 'officialHome': HOME[agency]}
    if agency == 'hometax':
        return result | {'state': 'link_only', 'navigation': '전체메뉴 → 기타 → 고객센터 → 자료실'}
    if file is None:
        return result | {'state': 'missing'}
    try:
        with file.open('rb') as stream:
            data = stream.read(SNAPSHOT_MAX_BYTES + 1)
        if len(data) > SNAPSHOT_MAX_BYTES:
            return result | {'state': 'invalid'}
        snapshot = NewsSnapshot.model_validate_json(data)
    except FileNotFoundError:
        return result | {'state': 'missing'}
    except OSError, ValidationError:
        return result | {'state': 'invalid'}
    return current_news(
        from_snapshot(database, snapshot, agency, limit, now=now, use_law_feed=use_law_feed), limit, now=now
    )


def current_news(entry: dict, limit: int, *, now: datetime | None = None) -> dict:
    """Derive request-time freshness and apply the per-board limit without changing stored news."""
    now = now or datetime.now(KST)
    boards = []
    for source in entry.get('boards', []):
        board = dict(source)
        cutoff = board.get('staleAfter')
        if cutoff and board['status'] == 'ok' and datetime.fromisoformat(cutoff) < now:
            board['status'] = 'delayed'
        boards.append(board)
    shown: Counter[str] = Counter()
    items = []
    for item in entry.get('items', []):
        shown[item['board']] += 1
        if shown[item['board']] <= limit:
            items.append(item)
    return entry | {'boards': boards, 'items': items}


def from_snapshot(
    database: Path,
    snapshot: NewsSnapshot,
    agency: Agency,
    limit: int,
    *,
    now: datetime | None = None,
    use_law_feed: bool = True,
) -> dict:
    """Return the news response for an agency from a validated snapshot."""
    result = {'agency': agency, 'officialHome': HOME[agency]}
    if agency == 'hometax':
        return result | {'state': 'link_only', 'navigation': '전체메뉴 → 기타 → 고객센터 → 자료실'}
    entry = snapshot.agencies[agency]
    now = now or datetime.now(KST)
    boards = [
        {
            'name': board.name,
            'status': board.status,
            'lastSuccessAt': board.lastSuccessAt.astimezone(KST).isoformat() if board.lastSuccessAt else None,
            'staleAfter': board.staleAfter.astimezone(KST).isoformat() if board.staleAfter else None,
        }
        for board in entry.boards
    ]
    items = entry.items
    if agency == 'lawgo' and snapshot.lawNames and use_law_feed:
        try:
            items, stamp = law_news(database, snapshot.lawNames, now.astimezone(KST).date())
        except sqlite3.Error, ValueError:
            return result | {'state': 'unavailable'}
        if boards and stamp:
            try:
                collected = datetime.fromisoformat(stamp)
                if collected.utcoffset() is not None:
                    boards[0].update(
                        status='ok',
                        lastSuccessAt=collected.astimezone(KST).isoformat(),
                        staleAfter=(collected.astimezone(KST) + timedelta(hours=48)).isoformat(),
                    )
            except ValueError:
                pass
    return result | {
        'state': 'ok',
        'generatedAt': snapshot.generatedAt.astimezone(KST).isoformat(),
        'boards': boards,
        'items': [item.model_dump(mode='json') for item in latest(items, limit)],
    }
