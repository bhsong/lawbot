"""Loopback API for administrator reviews and calendar exports."""

import argparse
import calendar
import difflib
import os
import re
import sqlite3
import sys
from collections.abc import Callable
from datetime import date as Date
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from law_calendar import admin, auto_publish, erp_rules, forms, news
from law_calendar.automation import REASONS
from law_calendar.db import read_database
from law_calendar.models import (
    CalendarIndex,
    CalendarMonth,
    CalendarStatus,
    ChangePage,
    ErpFeed,
    ErpNews,
    ErpUpdates,
    HoldPage,
    PublicDetail,
    PublicFormChanges,
    PublicTaxSchedule,
)
from law_calendar.settings import DAILY_KEY, DB_KEY, load_environment
from lawbot_common.erp_daily import read_snapshot
from lawbot_common.erp_news import Agency
from lawbot_common.erp_rules import ErpRules, RuleSnapshot
from lawbot_common.logs import logger
from lawbot_common.tax_schedule import TaxSchedule

KST = timezone(timedelta(hours=9))


def month_bounds(value: str) -> tuple[str, str]:
    if not re.fullmatch(r'\d{4}-\d{2}', value):
        raise HTTPException(422, 'month must be YYYY-MM')
    try:
        first = Date.fromisoformat(value + '-01')
    except ValueError as exc:
        raise HTTPException(422, 'Invalid month') from exc
    return first.isoformat(), first.replace(day=calendar.monthrange(first.year, first.month)[1]).isoformat()


def civil_date(value: str) -> str:
    try:
        parsed = Date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(422, 'Invalid KST date') from exc
    if parsed.isoformat() != value:
        raise HTTPException(422, 'date must be YYYY-MM-DD')
    return value


def change_data(row) -> dict:
    """Return a public article change as the API dict."""
    item = {
        'id': row['id'],
        'eventId': row['event_id'],
        'date': row['event_on'],
        'lawName': row['law_name'],
        'article': row['article'],
        'summary': row['summary'],
        'status': row['status'],
        'before': row['before_text'],
        'after': row['after_text'],
        'comparable': bool(row['comparable']),
        'promulgatedOn': row['promulgated_on'],
        'effectiveOn': row['effective_on'],
        'sourceUrl': row['source_url'],
        'collectedAt': row['collected_at'],
        'verifiedAt': row['verified_at'],
        'reviewState': 'approved',
    }
    return item


def erp_updates(feed: Path | None) -> dict:
    """Read the approved ERP feed; a missing or malformed file never affects the law calendar."""
    if feed is None or not feed.is_file():
        return {'state': 'missing'}
    try:
        parsed = ErpFeed.model_validate_json(feed.read_bytes())
    except ValidationError:
        logger('law_calendar', 'calendar').warning('ERP feed is invalid: %s', feed.name)
        return {'state': 'invalid'}
    return {'state': 'ok', **parsed.model_dump(exclude={'schemaVersion'})}


def create_app(
    database: Path,
    *,
    erp_feed: Path | None = None,
    news_feed: Path | None = None,
    rules_feed: Path | None = None,
    daily_feed: Path | None = None,
    on_review: Callable[[], None] | None = None,
) -> FastAPI:
    """Create the calendar FastAPI app: public read-only API, admin router and no-store caching headers."""
    app = FastAPI(title='Law Calendar', version='0.2.0')

    @app.middleware('http')
    async def public_headers(request: Request, call_next):
        response = await call_next(request)
        # Revalidate every request so withdrawals cannot persist in browser caches.
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    @app.exception_handler(sqlite3.Error)
    async def database_unavailable(request: Request, exc: sqlite3.Error):
        return JSONResponse({'detail': 'Calendar data is unavailable'}, status_code=503)

    @app.get('/api/law-calendar', response_model=CalendarMonth, response_model_exclude_unset=True)
    def monthly(month: str):
        start, end = month_bounds(month)
        with read_database(database) as conn:
            rows = conn.execute(
                """SELECT event_on, COUNT(*) AS effective_count
                FROM public_calendar_events WHERE event_on BETWEEN ? AND ? GROUP BY event_on ORDER BY event_on""",
                (start, end),
            ).fetchall()
        days = [dict(row) for row in rows]
        return {'month': month, 'timezone': 'Asia/Seoul', 'days': days}

    @app.get('/api/law-calendar/months', response_model=CalendarIndex)
    def calendar_index(response: Response):
        schedule = read_tax_schedule(response)
        with read_database(database) as conn:
            rows = conn.execute(
                'SELECT DISTINCT substr(event_on,1,7) FROM public_calendar_events '
                'UNION SELECT DISTINCT substr(event_on,1,7) FROM form_changes'
            ).fetchall()
        today = erp_rules.today_kst()
        first = today.replace(day=1)
        nearby = (first - timedelta(days=1), first, first + timedelta(days=31))
        months = {row[0] for row in rows}
        months.update(day.isoformat()[:7] for day in nearby)
        if schedule:
            months.update(row.deadline_on.isoformat()[:7] for row in schedule.items)
        return {
            'months': sorted(months),
            'erpRuleDates': [(today + timedelta(days=offset)).isoformat() for offset in range(-1, 3)],
        }

    @app.get('/api/form-changes', response_model=PublicFormChanges)
    def form_changes(month: str):
        start, end = month_bounds(month)
        with read_database(database) as conn:
            rows = conn.execute(
                'SELECT * FROM form_changes WHERE event_on BETWEEN ? AND ? ORDER BY event_on,law_name,form_id,id',
                (start, end),
            ).fetchall()
        return {'items': [forms.form_data(row) for row in rows]}

    @app.get('/api/law-events', response_model=ChangePage, response_model_exclude_unset=True)
    def events(
        date: str | None = None,
        month: str | None = None,
        type: Literal['effective'] = 'effective',
        page: int = Query(1, ge=1, le=100000),
        page_size: int = Query(100, ge=1, le=100),
    ):
        if (date is None) == (month is None):
            raise HTTPException(422, 'Specify exactly one of date or month')
        start, end = month_bounds(month) if month is not None else (civil_date(date or ''),) * 2
        where = 'event_on BETWEEN ? AND ?'
        params: list = [start, end]
        with read_database(database) as conn:
            total = conn.execute(f'SELECT COUNT(*) FROM public_calendar_events WHERE {where}', params).fetchone()[0]
            rows = conn.execute(
                f'SELECT * FROM public_calendar_events WHERE {where} ORDER BY event_on,event_id,id LIMIT ? OFFSET ?',
                [*params, page_size, (page - 1) * page_size],
            ).fetchall()
        return {'items': [change_data(row) for row in rows], 'total': total, 'page': page, 'page_size': page_size}

    @app.get('/api/law-changes/{change_id}', response_model=PublicDetail, response_model_exclude_unset=True)
    def detail(change_id: str):
        with read_database(database) as conn:
            conn.execute('BEGIN')
            row = conn.execute('SELECT * FROM public_calendar_events WHERE id=?', (change_id,)).fetchone()
            if row is None:
                raise HTTPException(404, 'Change not found')
            result = change_data(row)
        result['diff'] = (
            list(difflib.ndiff((row['before_text'] or '').splitlines(), (row['after_text'] or '').splitlines()))
            if row['comparable']
            else None
        )
        return result

    @app.get('/api/law-calendar/status', response_model=CalendarStatus, response_model_exclude_unset=True)
    def status():
        with read_database(database) as conn:
            row = conn.execute('SELECT collected_at,verified_at FROM collection_status WHERE id=1').fetchone()
        collected, verified = (row['collected_at'], row['verified_at']) if row else (None, None)
        delayed = True
        if collected:
            try:
                stamp = datetime.fromisoformat(collected)
                delayed = stamp.tzinfo is None or datetime.now(KST) - stamp > timedelta(hours=48)
            except ValueError:
                pass
        result = {'collectedAt': collected, 'verifiedAt': verified, 'delayed': delayed, 'timezone': 'Asia/Seoul'}
        return result

    @app.get('/api/law-holds', response_model=HoldPage)
    def holds(
        page: int = Query(1, ge=1, le=100000),
        page_size: int = Query(20, ge=1, le=100),
        type: Literal['effective'] = 'effective',
    ):
        params = (page_size, (page - 1) * page_size)
        with read_database(database) as conn:
            conn.execute('BEGIN')
            total = conn.execute('SELECT COUNT(*) FROM public_holds').fetchone()[0]
            rows = conn.execute(
                'SELECT * FROM public_holds ORDER BY law_name,article,id LIMIT ? OFFSET ?', params
            ).fetchall()
            items = [
                {
                    'id': row['id'],
                    'lawName': row['law_name'],
                    'article': row['article'],
                    'reason': REASONS.get(row['reason'], REASONS['missing']),
                    'sourceUrl': row['source_url'],
                    'collectedAt': row['collected_at'],
                }
                for row in rows
            ]
        return {'items': items, 'total': total, 'page': page, 'page_size': page_size}

    def daily_snapshot(response: Response) -> dict | None:
        if daily_feed is None:
            return None
        try:
            snapshot = read_snapshot(daily_feed)
        except FileNotFoundError:
            return {'state': 'missing'}
        except OSError, ValueError:
            return {'state': 'invalid'}
        response.headers['X-ERP-Snapshot'] = snapshot['snapshotHash']
        return snapshot

    def read_tax_schedule(response: Response) -> TaxSchedule | None:
        snapshot = daily_snapshot(response) or {}
        if snapshot.get('state') in {'missing', 'invalid'}:
            raise HTTPException(503, 'Tax schedule unavailable')
        schedule = snapshot.get('feeds', {}).get('taxSchedule')
        if not schedule:
            return None
        try:
            return TaxSchedule.model_validate(schedule)
        except ValidationError as exc:
            raise HTTPException(503, 'Tax schedule unavailable') from exc

    @app.get('/api/tax-schedule', response_model=PublicTaxSchedule)
    def tax_schedule(month: str, response: Response):
        start, end = month_bounds(month)
        verified = read_tax_schedule(response)
        if verified is None:
            return {'items': [], 'confirmedAt': None}
        items = [
            {
                'id': row.upstream_id,
                'title': row.title,
                'date': row.deadline_on.isoformat(),
                'targetPeriod': row.target_period,
                'sourceUrl': row.canonical_url,
            }
            for row in verified.items
            if start <= row.deadline_on.isoformat() <= end
        ]
        return {
            'items': sorted(items, key=lambda row: (row['date'], row['title'], row['id'])),
            'confirmedAt': verified.confirmedAt.isoformat(),
        }

    @app.get('/api/erp-updates', response_model=ErpUpdates)
    def erp(response: Response):
        snapshot = daily_snapshot(response)
        if snapshot is None:
            return erp_updates(erp_feed)
        return snapshot.get('feeds', {}).get('erp', {'state': snapshot.get('state', 'invalid')})

    @app.get('/api/erp-updates/status')
    def erp_status(response: Response):
        snapshot = daily_snapshot(response)
        if snapshot is None:
            return {'state': 'unconfigured'}
        return {
            key: value
            for key, value in snapshot.items()
            if key
            in (
                'state',
                'status',
                'dayKst',
                'cutoffAt',
                'snapshotHash',
                'sources',
            )
        }

    @app.get('/api/erp-updates/v2', response_model=ErpRules)
    def erp_rule_versions(response: Response, asOf: str | None = None, targetOn: str | None = None):
        as_of = Date.fromisoformat(civil_date(asOf)) if asOf is not None else erp_rules.today_kst()
        target = Date.fromisoformat(civil_date(targetOn)) if targetOn is not None else as_of
        snapshot = daily_snapshot(response)
        if snapshot is None:
            return erp_rules.read(rules_feed, as_of, target)
        rules = snapshot.get('feeds', {}).get('rules')
        if rules:
            return erp_rules.from_snapshot(RuleSnapshot.model_validate(rules), as_of, target)
        return ErpRules(state=snapshot.get('state', 'missing'), asOfDate=as_of)

    @app.get('/api/erp-news/latest', response_model=ErpNews)
    def latest_news(response: Response, agency: Agency, limit: int = Query(10, ge=1, le=10)):
        snapshot = daily_snapshot(response)
        if snapshot is None or agency == 'hometax':
            return news.response(database, news_feed, agency, limit)
        entry = snapshot.get('feeds', {}).get('news', {}).get(agency)
        if entry is None:
            return {'agency': agency, 'officialHome': news.HOME[agency], 'state': snapshot.get('state', 'missing')}
        if agency == 'lawgo':
            entry = news.filter_law_news(database, entry)
        return news.current_news(entry, limit)

    app.include_router(admin.router(database, on_review=on_review))
    return app


def main() -> int | None:
    if sys.argv[1:2] == ['export']:
        from law_calendar.export import main as export_main

        export_main(sys.argv[2:])
        return

    if sys.argv[1:2] == ['publish']:
        from law_calendar.publish import main as publish_main

        return publish_main(sys.argv[2:])

    load_environment(logger('law_calendar', 'calendar'))
    parser = argparse.ArgumentParser(description='Independent calendar API')
    parser.add_argument('--database', type=Path, default=os.environ.get(DB_KEY))
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--erp-feed', type=Path, default=os.environ.get('LAWBOT_CALENDAR_ERP_FEED'))
    parser.add_argument('--news-feed', type=Path, default=os.environ.get('LAWBOT_CALENDAR_NEWS_FEED'))
    parser.add_argument('--erp-rules-feed', type=Path, default=os.environ.get('LAWBOT_CALENDAR_ERP_RULES_FEED'))
    parser.add_argument('--erp-daily-feed', type=Path, default=os.environ.get(DAILY_KEY))
    args = parser.parse_args()
    if args.database is None or not 1 <= args.port <= 65535:
        parser.error('An explicit database and valid port are required')
    uvicorn.run(
        create_app(
            args.database,
            erp_feed=args.erp_feed,
            news_feed=args.news_feed,
            rules_feed=args.erp_rules_feed,
            daily_feed=args.erp_daily_feed,
            on_review=partial(auto_publish.schedule, args.database),
        ),
        host='127.0.0.1',
        port=args.port,
    )


if __name__ == '__main__':
    sys.exit(main())
