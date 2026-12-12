"""Tests for the tax calculators against hand-calculated results."""

import csv
import hashlib
from pathlib import Path

import pytest

from lawbot.calculators import ARTICLE_HASHES, calculate

MEDICAL = 'medical_expense_credit'
MIDYEAR = 'midyear_income_tax'
YEAR = 2026


@pytest.mark.parametrize(
    'extra,expected',
    [
        # §59-4(2), Decree §118-5(1): (3,000,000 − 1,000,000 − 1,500,000) × 15% = 75,000 KRW.
        ({'medical_expenses': '300만 원', 'insurance_reimbursement': '100만 원'}, 75_000),
        # §59-4(2)1: boundary where medical expenses equal total salary × 3%.
        ({'medical_expenses': '150만원'}, 0),
        # Decree §118-5(1): fully reimbursed by indemnity insurance, so the out-of-pocket amount is 0 KRW.
        ({'medical_expenses': '300만원', 'insurance_reimbursement': '300만원'}, 0),
        # §59-4(2)1: min(12,000,000 − 1,500,000, 7,000,000) × 15%.
        ({'medical_expenses': '1200만원', 'medical_category': '일반 부양가족'}, 1_050_000),
        # §59-4(2)2가: (12,000,000 − 1,500,000) × 15%; no 7,000,000 KRW cap for the taxpayer.
        ({'medical_expenses': '1200만원', 'medical_category': '본인'}, 1_575_000),
        # §59-4(2)2다: dependent aged 70, (10,000,000 − 1,500,000) × 15%.
        ({'medical_expenses': '1000만원', 'medical_category': '70세'}, 1_275_000),
        # §59-4(2)4 and Decree §118-5(6): (5,000,000 − 500,000 − 1,500,000) × 30%.
        ({'medical_expenses': '500만원', 'medical_category': '난임시술', 'insurance_reimbursement': '50만원'}, 900_000),
        # §59-4(2)3 and Decree §118-5(5): (4,000,000 − 1,500,000) × 20%.
        ({'medical_expenses': '400만원', 'medical_category': '미숙아', 'insurance_reimbursement': '0원'}, 500_000),
        # §59-4(2)1→2→3→4: the 1,500,000 threshold uses up general 800,000, self 300,000 and premature infant 400,000.
        # remaining premature infant 200,000 × 20% + infertility 1,000,000 × 30% = 340,000.
        (
            {
                'general_expenses': '80만원',
                'unlimited_expenses': '30만원',
                'premature_expenses': '60만원',
                'infertility_expenses': '100만원',
            },
            340_000,
        ),
        # §59-4(2)1→2→3→4: general min(10,000,000 − 1,500,000, 7,000,000) × 15%,
        # self 4,000,000 × 15%, premature infant 1,000,000 × 20% and infertility 500,000 × 30% sum to 2,000,000.
        (
            {
                'general_expenses': '1000만원',
                'unlimited_expenses': '400만원',
                'premature_expenses': '100만원',
                'infertility_expenses': '50만원',
            },
            2_000_000,
        ),
        # §59-4(2)1,2: general and self both 15%, below the 7,000,000 KRW cap. (1,700,000 − 100,000 − 1,500,000) × 15%.
        ({'general_expenses': '80만원', 'unlimited_expenses': '90만원', 'insurance_reimbursement': '10만원'}, 15_000),
        # §59-4(2)1,4: whatever the allocation, total net spending of 1,400,000 is below the 1,500,000 threshold.
        ({'general_expenses': '70만원', 'infertility_expenses': '80만원', 'insurance_reimbursement': '10만원'}, 0),
        # Decree §118-5(1): insurance payouts are not subtracted again from an amount stated after deduction.
        ({'net_medical_expenses': '200만원', 'insurance_reimbursement': '100만원'}, 75_000),
        # §59-4(2)2나: no cap for children aged 6 or under at the start of the tax period.
        ({'medical_expenses': '1200만원', 'medical_category': '6세 이하'}, 1_575_000),
        # §59-4(2)1,4 and Decree §118-5(1): general (1,000,000 − 300,000), infertility (1,600,000 − 100,000).
        # subtracting the remaining 800,000 of the 1,500,000 threshold from infertility gives (1,500,000 − 800,000) × 30%.
        (
            {
                'general_expenses': '100만원',
                'general_reimbursement': '30만원',
                'infertility_expenses': '160만원',
                'infertility_reimbursement': '10만원',
            },
            210_000,
        ),
    ],
)
def test_medical_credit_hand_calculated(extra, expected):
    result = calculate(MEDICAL, {'gross_pay': '5천만 원', **extra}, year=YEAR).as_dict()
    assert result['status'] == 'calculated'
    assert result['results'] == [{'label': '의료비 세액공제', 'value': expected}]
    assert all(step['article'] in ARTICLE_HASHES[MEDICAL] for step in result['steps'])


@pytest.mark.parametrize(
    'pay,extra,national,local',
    [
        # §47 70% (3,500,000); after §50 1,500,000 the tax base is 0 and the determined tax 0.
        ('500만원', {}, 0, 0),
        # §47 3,500,000 + 5,000,000 × 40% = 5,500,000. §55 tax base 3,000,000 × 6% = 180,000.
        # 0 KRW after the §59 99,000 KRW and §59-4(9) 130,000 KRW credits.
        ('1000만원', {}, 0, 0),
        # §47 7,500,000, §50 1,500,000. §55 6,000,000 × 6% = 360,000, §59 198,000, §59-4(9) 130,000.
        ('1500만원', {}, 32_000, 3_200),
        # §47 8,250,000, §50 1,500,000. §55 10,250,000 × 6% = 615,000 − §59 338,250 − standard 130,000.
        ('2000만원', {}, 146_750, 14_675),
        # §51-3 pension 1,000,000. §55 tax base 9,250,000 × 6% = 555,000 − §59 305,250 − standard 130,000.
        ('2000만원', {'pension_premium': '100만원'}, 119_750, 11_975),
        # §51-3 1,000,000, §52 700,000. With the insurance premium deduction, tax base 8,550,000 × 6% = 513,000 − §59 282,150.
        # With the standard tax credit, tax base 9,250,000 × 6% = 555,000 − §59 305,250 − §59-4(9) 130,000.
        (
            '2000만원',
            {'pension_premium': '100만원', 'health_premium': '50만원', 'employment_premium': '20만원'},
            119_750,
            11_975,
        ),
        # §47 10,200,000. §55 tax base 21,300,000: 840,000 + 7,300,000 × 15% = 1,935,000 − §59 cap 740,000 − standard 130,000.
        ('3300만원', {}, 1_065_000, 106_500),
        # §47 12,000,000. §55 tax base 31,500,000: 840,000 + 17,500,000 × 15% = 3,465,000 − §59 minimum 660,000 − standard 130,000.
        ('4500만원', {}, 2_675_000, 267_500),
        # §47 12,250,000. §55 tax base 36,250,000: 840,000 + 22,250,000 × 15% = 4,177,500 − §59 660,000 − standard 130,000.
        ('5000만원', {}, 3_387_500, 338_750),
        # §47 13,250,000. §55 tax base 55,250,000: 6,240,000 + 5,250,000 × 24% = 7,500,000 − §59 660,000 − standard 130,000.
        ('7000만원', {}, 6_710_000, 671_000),
        # §47 13,255,000. §55 6,240,000 + 5,345,000 × 24% = 7,522,800 − §59 (660,000 − 100,000 × 50%) − standard 130,000.
        ('7010만원', {}, 6_782_800, 678_280),
        # §47 14,750,000. §55 6,240,000 + 33,750,000 × 24% = 14,340,000 − §59 500,000 − standard 130,000.
        ('1억원', {}, 13_710_000, 1_371_000),
        # §47 15,150,000. §55 15,360,000 + 15,350,000 × 35% = 20,732,500 − §59 500,000 − standard 130,000.
        ('1억 2천만원', {}, 20_102_500, 2_010_250),
        # §47 15,154,000. §55 15,360,000 + 15,460,000 × 35% = 20,801,100 − §59 (500,000 − 200,000 × 50%) − standard 130,000.
        ('1억 2020만원', {}, 20_271_100, 2_027_110),
        # §47 capped at 20,000,000. §55 94,060,000 + 78,500,000 × 40% = 125,460,000 − §59 200,000 − standard 130,000.
        ('4억원', {}, 125_130_000, 12_513_000),
        # §47 capped at 20,000,000. §55 384,060,000 + 78,500,000 × 45% = 419,385,000 − §59 200,000 − standard 130,000.
        ('11억원', {}, 419_055_000, 41_905_500),
    ],
)
def test_midyear_tax_hand_calculated(pay, extra, national, local):
    result = calculate(MIDYEAR, {'gross_pay': pay, **extra}, year=YEAR).as_dict()
    assert result['status'] == 'calculated'
    # Local Tax Act §103-15(1): local tax is the determined tax × 10%.
    assert result['results'] == [{'label': '결정세액', 'value': national}, {'label': '개인지방소득세', 'value': local}]
    assert all(step['article'] in ARTICLE_HASHES[MIDYEAR] for step in result['steps'])


@pytest.mark.parametrize(
    'inputs,a,b,selected',
    [
        # CR025, §52 1,200,000. §55 840,000 + (tax base − 14,000,000) × 15%. §59 cap 684,000 KRW.
        # A 2,647,500 − 684,000. B 2,827,500 − 684,000 − §59-4(9) 130,000.
        (
            {'gross_pay': '4000만원', 'health_premium': '120만원'},
            (26_050_000, 2_647_500, 1_963_500),
            (27_250_000, 2_827_500, 2_013_500),
            'A',
        ),
        # CR026, §52 190,000. §55 840,000 + (tax base − 14,000,000) × 15%. §59 credits 55% of the computed tax.
        # A 886,500 − 487,575. B 915,000 − 503,250 − §59-4(9) 130,000.
        (
            {'gross_pay': '2500만원', 'employment_premium': '19만원'},
            (14_310_000, 886_500, 398_925),
            (14_500_000, 915_000, 281_750),
            'B',
        ),
        # CR029, §51-3 2,500,000 deducted on both sides, §52 2,500,000 deducted in A.
        # §55 6,240,000 + (tax base − 50,000,000) × 24%. §59 cap 500,000; only B adds the §59-4(9) 130,000 credit.
        (
            {
                'gross_pay': '8000만원',
                'pension_premium': '250만원',
                'health_premium': '200만원',
                'employment_premium': '50만원',
            },
            (59_750_000, 8_580_000, 8_080_000),
            (62_250_000, 9_180_000, 8_550_000),
            'A',
        ),
        # §55 40% bracket. The §52 325,000 KRW deduction lowers the computed tax by 130,000 KRW.
        # §59 cap 200,000. The saving equals the §59-4(9) 130,000 KRW credit, so A is chosen.
        (
            {'gross_pay': '4억원', 'health_premium': '325,000원'},
            (378_175_000, 125_330_000, 125_130_000),
            (378_500_000, 125_460_000, 125_130_000),
            'A',
        ),
    ],
)
def test_midyear_compares_both_claims(inputs, a, b, selected):
    result = calculate(MIDYEAR, inputs, year=YEAR).as_dict()
    steps = {step['label']: step for step in result['steps']}
    for option, expected in (('A 보험료 공제 적용', a), ('B 표준세액공제 적용', b)):
        assert tuple(steps[f'{option} · {name}']['value'] for name in ('과세표준', '산출세액', '결정세액')) == expected
    detail = '세액이 적은 쪽' if a[2] != b[2] else '결정세액 동일'
    assert steps['선택']['value'] == f'{selected} ({detail})'
    national = min(a[2], b[2])
    assert result['results'] == [
        {'label': '결정세액', 'value': national},
        {'label': '개인지방소득세', 'value': national // 10},
    ]


def test_midyear_separate_long_term_care_premium_and_selected_settlement():
    result = calculate(
        MIDYEAR,
        {
            'gross_pay': '2000만원',
            'pension_premium': '100만원',
            'health_premium': '50만원',
            'long_term_care_premium': '5만원',
            'employment_premium': '20만원',
            'withheld_income_tax': '15만원',
            'withheld_local_tax': '1만원',
        },
        year=YEAR,
    ).as_dict()
    rows = {row['label']: row for row in result['inputs']}
    assert rows['장기요양보험료'] == {'label': '장기요양보험료', 'value': 50_000, 'source': '질문: 5만원'}
    steps = {step['label']: step for step in result['steps']}
    # §51-3 pension 1,000,000 deducted on both sides. §52 health 500,000 + long-term care 50,000 + employment 200,000.
    # A: tax base 8,500,000 × 6% = 510,000 KRW − §59 280,500 KRW.
    # B: tax base 9,250,000 × 6% = 555,000 KRW − §59 305,250 KRW − §59-4(9) 130,000 KRW.
    assert steps['A 보험료 공제 적용 · 과세표준']['value'] == 8_500_000
    assert steps['A 보험료 공제 적용 · 결정세액']['value'] == 229_500
    assert steps['B 표준세액공제 적용 · 과세표준']['value'] == 9_250_000
    # §137 150,000 − 119,750 KRW. Under Local Tax Act §103-15, prepaid tax is subtracted from the determined tax × 10%.
    assert result['results'] == [
        {'label': '결정세액', 'value': 119_750},
        {'label': '개인지방소득세', 'value': 11_975},
        {'label': '소득세 환급액', 'value': 30_250},
        {'label': '개인지방소득세 추가납부액', 'value': 1_975},
    ]


def test_settlement_refund_and_additional_payment_have_separate_tax_bases():
    result = calculate(
        MIDYEAR,
        {'gross_pay': '1500만원', 'withheld_income_tax': '4만원', 'withheld_local_tax': '3천원'},
        year=YEAR,
    ).as_dict()
    # §137: 32,000 − 40,000 = −8,000. Local Tax Act §103-15: 3,200 − 3,000 = 200.
    assert result['results'][2:] == [
        {'label': '소득세 환급액', 'value': 8_000},
        {'label': '개인지방소득세 추가납부액', 'value': 200},
    ]


def test_missing_values_and_explicit_zero_have_distinct_provenance():
    result = calculate(MIDYEAR, {'gross_pay': '1500만원', 'pension_premium': '0원'}, year=YEAR, year_source='2026년')
    rows = {row['label']: row for row in result.as_dict()['inputs']}
    assert rows['총급여액'] == {'label': '총급여액', 'value': 15_000_000, 'source': '질문: 1500만원'}
    assert rows['귀속연도'] == {'label': '귀속연도', 'value': '2026년', 'source': '질문: 2026년'}
    assert rows['연금보험료']['source'] == '질문: 0원'
    assert rows['건강보험료']['source'] == '미입력(0)'
    assert rows['건강보험료']['value'] == 0


@pytest.mark.parametrize(
    'name,inputs,year,reason,fragment',
    [
        (MEDICAL, {'medical_expenses': '200만원'}, YEAR, 'missing_required', '총급여액'),
        (MEDICAL, {'gross_pay': '5000만원'}, YEAR, 'missing_required', '의료비'),
        (MIDYEAR, {'pension_premium': '10만원'}, YEAR, 'missing_required', '총급여액'),
        (MIDYEAR, {'gross_pay': '5000만원'}, 2010, 'unsupported_year', '2010년'),
        (MEDICAL, {'gross_pay': '5000만원', 'medical_expenses': '1200만원'}, YEAR, 'ambiguous_input', '구분'),
        (
            MEDICAL,
            {'gross_pay': '5000만원', 'medical_expenses': '300만원', 'insurance_reimbursement': '400만원'},
            YEAR,
            'ambiguous_input',
            '실손의료보험금',
        ),
        (
            MEDICAL,
            {
                'gross_pay': '5000만원',
                'general_expenses': '250만원',
                'infertility_expenses': '250만원',
                'insurance_reimbursement': '100만원',
            },
            YEAR,
            'ambiguous_input',
            '구분',
        ),
        (
            MEDICAL,
            {
                'gross_pay': '5000만원',
                'medical_expenses': '300만원',
                'net_medical_expenses': '200만원',
                'insurance_reimbursement': '50만원',
            },
            YEAR,
            'ambiguous_input',
            '차감',
        ),
    ],
)
def test_guidance_has_concrete_request_and_articles(name, inputs, year, reason, fragment):
    calculation = calculate(name, inputs, year=year)
    payload = calculation.as_dict()
    assert calculation.reason == reason
    assert payload['status'] == 'guidance'
    assert fragment in payload['message']
    assert payload['articles']
    assert not payload['results']


def test_amount_conversion_failures_are_left_for_router():
    with pytest.raises(ValueError):
        calculate(MIDYEAR, {'gross_pay': '퇴사 예정'}, year=YEAR)


def test_article_hashes_are_for_the_exact_v5_bodies():
    root = Path(__file__).resolve().parents[3] / 'data' / 'v5'
    articles = {}
    for path in ('law_articles_v5_decree.csv', 'articles_v5.csv'):
        with (root / path).open(encoding='utf-8-sig', newline='') as file:
            for row in csv.DictReader(file):
                if row['deleted'] == '0':
                    articles[row['article_id']] = hashlib.sha256(row['text'].encode()).hexdigest()
    assert set(ARTICLE_HASHES) == {
        MEDICAL,
        MIDYEAR,
        'severance_pay',
        'annual_leave_days',
        'weekly_holiday_pay',
        'monthly_minimum_wage',
        'premium_pay',
    }
    for hashes in ARTICLE_HASHES.values():
        assert hashes
        assert hashes == {article: articles[article] for article in hashes}
