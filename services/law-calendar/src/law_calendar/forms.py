"""Import verified attachment notifications; placement always uses their KST detection day."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from law_calendar.db import write_database
from law_calendar.import_failures import ImportInputError, record_import_failure
from law_calendar.ingest import digest, inside, utc_now
from law_calendar.models import PublicFormChange
from law_calendar.validation import civil_date, official_url, timestamp

SOURCE = 'lawgo_forms'
CHANGE_TYPES = ('attachment_added', 'attachment_changed', 'attachment_removed')
CHANGE_KINDS: dict[str, Literal['added', 'changed', 'removed']] = {
    'attachment_added': 'added',
    'attachment_changed': 'changed',
    'attachment_removed': 'removed',
}
KST = timezone(timedelta(hours=9))


class FormSide(BaseModel):
    text: str
    version_key: str = Field(pattern=r'^[0-9a-f]{64}$')


class FormTarget(BaseModel):
    law_name: str = Field(min_length=1)
    item_name: str | None = None
    item_id: str = Field(min_length=1)
    kind: Literal['별표', '서식']


class FormContext(BaseModel):
    source_url: str


class FormDates(BaseModel):
    effective_dates: list[str] = []


class FormEvent(BaseModel):
    model_config = ConfigDict(strict=True)
    event_id: str = Field(min_length=1)
    source: Literal['lawgo_forms']
    change_type: Literal['attachment_added', 'attachment_changed', 'attachment_removed']
    detected_at: str
    target: FormTarget
    dates: FormDates
    old: FormSide | None
    new: FormSide | None
    context: FormContext


def import_form(database: Path, home: Path, path: Path) -> bool:
    """Import one attachment (appended table or form) change event; return True when a change was added."""
    raw = inside(home, path).read_text(encoding='utf-8')
    event = FormEvent.model_validate_json(raw)
    detected = datetime.fromisoformat(timestamp(event.detected_at))
    source_url = official_url(event.context.source_url)
    expected = {
        'attachment_added': (False, True),
        'attachment_changed': (True, True),
        'attachment_removed': (True, False),
    }
    if (event.old is not None, event.new is not None) != expected[event.change_type]:
        raise ImportInputError('Attachment sides do not match its change type')
    texts = {}
    for name, side in (('old', event.old), ('new', event.new)):
        if side is not None:
            content = inside(home, home / side.text).read_bytes()
            if hashlib.sha256(content).hexdigest() != side.version_key:
                raise ImportInputError('Saved attachment text hash does not match its version')
            texts[name] = content.decode('utf-8')
    if event.old and event.new and texts['old'] == texts['new']:
        raise ImportInputError('Attachment notification has no text change')
    # Only the attachment-specific mapping is evidence; the parent law date is ignored.
    dates = sorted({civil_date(day) for day in event.dates.effective_dates})
    change = PublicFormChange(
        id=digest(SOURCE + ':' + event.event_id),
        date=detected.astimezone(KST).date().isoformat(),
        dateBasis='detected',
        lawName=event.target.law_name,
        title=event.target.item_name or event.target.item_id,
        formId=event.target.item_id,
        kind=event.target.kind,
        changeType=CHANGE_KINDS[event.change_type],
        sourceUrl=source_url,
        collectedAt=event.detected_at,
        effectiveOn=dates[0] if len(dates) == 1 else None,
    )
    with write_database(database) as conn:
        cursor = conn.execute(
            'INSERT INTO form_changes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(upstream_id) DO NOTHING',
            (
                change.id,
                event.event_id,
                change.date,
                change.dateBasis,
                change.lawName,
                change.title,
                change.formId,
                change.kind,
                change.changeType,
                change.sourceUrl,
                change.collectedAt,
                change.effectiveOn,
                raw,
                json.dumps(texts, ensure_ascii=False, sort_keys=True),
                utc_now(),
            ),
        )
        return bool(cursor.rowcount)


def import_forms(database: Path, home: Path, events: list[tuple[Path, dict]]) -> dict[str, int]:
    result = {'imported': 0, 'unchanged': 0, 'failed': 0}
    for path, event in events:
        try:
            changed = import_form(database, home, path)
        except (OSError, ValueError) as exc:
            record_import_failure(database, SOURCE, event['event_id'], exc)
            result['failed'] += 1
        else:
            result['imported' if changed else 'unchanged'] += 1
    return result


def form_data(row) -> dict:
    return {
        'id': row['id'],
        'date': row['event_on'],
        'dateBasis': row['date_basis'],
        'lawName': row['law_name'],
        'title': row['title'],
        'formId': row['form_id'],
        'kind': row['kind'],
        'changeType': row['change_type'],
        'sourceUrl': row['source_url'],
        'collectedAt': row['collected_at'],
        'effectiveOn': row['effective_on'],
    }
