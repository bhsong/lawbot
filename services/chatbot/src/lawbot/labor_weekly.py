"""Calculate statutory pay for one eligible weekly holiday."""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import replace
from fractions import Fraction
from typing import TYPE_CHECKING

from lawbot.calc_numbers import parse_count, parse_hours, parse_labor_amount
from lawbot.labor_language import classify_employment, is_uncertain, normalize_fact

if TYPE_CHECKING:
    from lawbot.calculators import Calculation, InputRow, Step

FIELDS = {
    'hourly_wage': 'money',
    'weekly_scheduled_hours': 'hours',
    'four_week_scheduled_hours': 'hours',
    'paid_holiday_hours': 'hours',
    'reference_days_per_week': 'count',
    'four_week_reference_days': 'count',
    'attendance': 'fact',
    'employment': 'fact',
}

_ARTICLE_HOLIDAY = '근로기준법 제55조'
_ARTICLE_ATTENDANCE = '근로기준법 시행령 제30조'
_ARTICLE_PART_TIME = '근로기준법 시행령 제9조'
_ARTICLE_WAGE = '근로기준법 시행령 제6조'
_LABELS = {
    'hourly_wage': '통상시급',
    'weekly_scheduled_hours': '4주 평균 주 소정근로시간',
    'four_week_scheduled_hours': '4주간 소정근로시간 합계',
    'paid_holiday_hours': '유급주휴시간',
    'reference_days_per_week': '비교 통상근로자의 주 소정근로일수',
    'four_week_reference_days': '같은 4주간 비교 통상근로자의 소정근로일수',
    'attendance': '해당 주 소정근로일 개근 여부',
    'employment': '해당 주 근로관계 존속 여부',
}
_NO_ABSENCE = re.compile(r'결근(?:하지않|이?없)|개근을?(?:하지)?못한적(?:이|은|도)?없')
_ABSENCE = re.compile(r'개근(?:을?(?:하지(?:않|못)|못)|이?아니)|미개근|결근')
_ATTENDED = re.compile(r'개근|소정근로일(?:을|에)?(?:모두|전부)출근')
_HOUR_TEXT = r'\d+(?:\.\d+)?\s*시간(?:\s*\d+(?:\.\d+)?\s*분)?'
_HOUR_EVIDENCE = {
    'paid_holiday_hours': re.compile(rf'(?:유급\s*)?주휴(?:\s*시간)?\s*+(?:(?:은|는|이|:)\s*+)?({_HOUR_TEXT})'),
    'weekly_scheduled_hours': re.compile(
        rf'주\s*(?:평균\s*)?소정(?:\s*근로)?(?:\s*시간)?\s*+(?:(?:은|는|이|:)\s*+)?({_HOUR_TEXT})'
    ),
}


def _attendance(source: str) -> bool | None:
    if is_uncertain(source):
        return None
    text = normalize_fact(source)
    text, no_absence = _NO_ABSENCE.subn(' ', text)
    text, absence = _ABSENCE.subn(' ', text)
    attended = no_absence > 0 or _ATTENDED.search(text) is not None
    if absence and attended:
        return None
    if absence:
        return False
    return True if attended else None


def _employment(source: str) -> bool | None:
    return classify_employment(source, weekly=True)


FACT_LABELS = {field: _LABELS[field] for field in ('attendance', 'employment')}
_FACT_PARSERS = {'attendance': _attendance, 'employment': _employment}


def fact_polarity(field: str, evidence: str) -> bool | None:
    """Return the polarity the wording itself makes certain, or None."""
    parse = _FACT_PARSERS.get(field)
    return parse(evidence) if parse is not None else None


def question_issue(question: str, inputs: Mapping[str, str], facts: Mapping[str, bool] | None = None) -> str | None:
    """Reject excerpts that omit material qualifications to an extracted fact.

    With model-judged ``facts`` a clause vetoes only when its own wording has the
    opposite certain polarity; without them the excerpt must match every clause.
    """
    clauses = re.split(r'[!?\n,;]|(?<!\d)\.|\.(?!\d)', question)
    for field, parse in _FACT_PARSERS.items():
        if facts is not None and field in facts:
            if any((found := parse(clause)) is not None and found != facts[field] for clause in clauses):
                return f'{_LABELS[field]}를 확인해 주세요.'
        elif source := inputs.get(field):
            parsed = parse(source)
            for clause in clauses:
                in_context = parse(clause)
                if (source in clause or in_context is not None) and parsed != in_context:
                    return f'{_LABELS[field]}를 확인해 주세요.'
    normalized_question = unicodedata.normalize('NFKC', question)
    for field, evidence in _HOUR_EVIDENCE.items():
        stated = {parse_hours(match[1]) for match in evidence.finditer(normalized_question)}
        if not stated:
            continue
        try:
            extracted = parse_hours(inputs.get(field, ''))
        except ValueError:
            extracted = None
        if stated != {extracted}:
            return f'질문에 적힌 {_LABELS[field]}을 확인해 주세요.'
    return None


def _shown(value: Fraction | int) -> int | str:
    return int(value) if value == int(value) else f'{value:.4f}'.rstrip('0').rstrip('.')


def calculate(
    base: Calculation, inputs: Mapping[str, str], rules: dict, facts: Mapping[str, bool] | None = None
) -> Calculation:
    """Calculate statutory pay for one eligible weekly holiday from weekly hours, workdays, attendance and the hourly wage."""
    rows: list[InputRow] = []
    hours, days, judged = {}, {}, {}
    hourly_wage = None
    try:
        for key, source in inputs.items():
            field_type = FIELDS.get(key)
            if field_type == 'hours':
                hours[key] = value = parse_hours(source)
                rows.append(
                    {'label': _LABELS[key], 'value': _shown(value), 'unit': '시간', 'source': f'질문: {source}'}
                )
            elif field_type == 'count':
                days[key] = value = parse_count(source, '일')
                rows.append({'label': _LABELS[key], 'value': value, 'unit': '일', 'source': f'질문: {source}'})
            elif key == 'hourly_wage':
                hourly_wage = parse_labor_amount(source)
                rows.append({'label': _LABELS[key], 'value': hourly_wage, 'unit': '원', 'source': f'질문: {source}'})
            elif field_type == 'fact':
                judged[key] = facts[key] if facts is not None and key in facts else _FACT_PARSERS[key](source)
                rows.append({'label': _LABELS[key], 'value': source, 'source': f'질문: {source}'})
    except ValueError:
        return replace(
            base, reason='ambiguous_input', message='통상시급과 소정근로시간·일수를 하나의 값으로 알려 주세요.'
        )
    base = replace(base, inputs=(*base.inputs, *rows))

    def guidance(message: str, reason: str = 'missing_required') -> Calculation:
        return replace(base, reason=reason, message=message)

    assessment_weeks = rules['assessment_weeks']['value']
    minimum_hours = rules['minimum_weekly_hours']['value']
    week_days = rules['qualifying_week_days']['value']
    weekly_hours = hours.get('weekly_scheduled_hours')
    period_hours = hours.get('four_week_scheduled_hours')
    if period_hours is not None:
        average = period_hours / assessment_weeks
        if weekly_hours is not None and weekly_hours != average:
            return guidance('같은 기간의 주 평균 소정근로시간과 소정근로시간 합계를 확인해 주세요.', 'ambiguous_input')
        weekly_hours = average

    steps: list[Step] = []
    if weekly_hours is not None:
        steps.append(
            {
                'label': '주 평균 소정근로시간',
                'formula': f'{assessment_weeks}주 소정근로시간 합계 ÷ {assessment_weeks}'
                if period_hours is not None
                else '주 평균 소정근로시간 입력값',
                'value': _shown(weekly_hours),
                'unit': '시간',
                'article': rules['minimum_weekly_hours']['article'],
            }
        )
    disqualifiers = (
        (
            weekly_hours is not None and weekly_hours < minimum_hours,
            f'주 평균 {minimum_hours}시간 미만',
            rules['minimum_weekly_hours']['article'],
        ),
        (judged.get('attendance') is False, '해당 주 소정근로일에 결근', _ARTICLE_ATTENDANCE),
        (
            judged.get('employment') is False,
            f'해당 주 {week_days}일 동안 근로관계 미유지',
            rules['qualifying_week_days']['article'],
        ),
    )
    for disqualified, formula, article in disqualifiers:
        if disqualified:
            steps.append({'label': '유급주휴시간', 'formula': formula, 'value': 0, 'unit': '시간', 'article': article})
            return replace(
                base,
                status='calculated',
                steps=tuple(steps),
                results=({'label': '주휴수당', 'value': 0, 'unit': '원'},),
            )

    missing = []
    if weekly_hours is None:
        missing.append('4주 평균 주 소정근로시간')
    missing.extend(_LABELS[key] for key in ('attendance', 'employment') if judged.get(key) is None)
    if hourly_wage is None:
        missing.append('통상시급')
    if missing:
        reason = (
            'ambiguous_input'
            if any(key in judged and judged[key] is None for key in ('attendance', 'employment'))
            else 'missing_required'
        )
        return guidance(f'{", ".join(missing)}를 알려 주시면 계산할 수 있습니다.', reason)
    assert weekly_hours is not None and hourly_wage is not None
    if hourly_wage <= 0:
        return guidance('통상시급을 확인해 주세요.', 'ambiguous_input')

    weekly_days = days.get('reference_days_per_week')
    period_days = days.get('four_week_reference_days')
    if weekly_days is not None and not 0 < weekly_days <= week_days:
        return guidance('비교 통상근로자의 주 소정근로일수를 확인해 주세요.', 'ambiguous_input')
    if period_days is not None and not 0 < period_days <= week_days * assessment_weeks:
        return guidance('비교 통상근로자의 소정근로일수 합계를 확인해 주세요.', 'ambiguous_input')
    if weekly_days is not None and period_days is not None and weekly_days * assessment_weeks != period_days:
        return guidance('같은 기간의 비교 통상근로자 소정근로일수를 확인해 주세요.', 'ambiguous_input')
    if period_days is None and weekly_days is not None:
        period_days = weekly_days * assessment_weeks
    proportional = weekly_hours * assessment_weeks / period_days if period_days is not None else None
    paid_hours = hours.get('paid_holiday_hours')
    if paid_hours is not None and proportional is not None and paid_hours != proportional:
        return guidance('유급주휴시간과 비교 통상근로자의 소정근로일수를 확인해 주세요.', 'ambiguous_input')
    if paid_hours is None:
        paid_hours = proportional
    if paid_hours is None:
        return guidance('유급주휴시간 또는 비교 통상근로자의 소정근로일수를 알려 주시면 계산할 수 있습니다.')
    if not 0 < paid_hours <= weekly_hours:
        return guidance('유급주휴시간을 확인해 주세요.', 'ambiguous_input')

    steps.extend(
        (
            {
                'label': '주휴 적용 요건',
                'formula': f'소정근로일 개근, 해당 주 {week_days}일 근로관계 유지',
                'value': '충족',
                'article': _ARTICLE_ATTENDANCE,
            },
            {
                'label': '유급주휴시간',
                'formula': f'{assessment_weeks}주 본인 소정근로시간 합계 ÷ 같은 기간 비교 통상근로자 소정근로일수'
                if proportional is not None
                else '유급주휴시간 입력값',
                'value': _shown(paid_hours),
                'unit': '시간',
                'article': _ARTICLE_PART_TIME if proportional is not None else _ARTICLE_HOLIDAY,
            },
        )
    )
    pay = paid_hours * hourly_wage
    display = ' (소수점 4자리 표시)' if pay.denominator != 1 else ''
    steps.append(
        {
            'label': '주휴수당',
            'formula': f'유급주휴시간 × 통상시급{display}',
            'value': _shown(pay),
            'unit': '원',
            'article': _ARTICLE_WAGE,
        }
    )
    return replace(
        base,
        status='calculated',
        steps=tuple(steps),
        results=({'label': '주휴수당', 'value': _shown(pay), 'unit': '원'},),
    )
