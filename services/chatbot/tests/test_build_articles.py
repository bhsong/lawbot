"""Article CSV generator (lawbot_tools.build_articles).

Unit tests build small temporary git repositories. Byte comparison with the repo CSVs using a real legalize-kr
runs with -m network (LEGALIZE_KR).
"""

import csv
import io
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from lawbot.paths import V4_ARTICLES, V4_DECREE_ARTICLES
from lawbot_common import law_scope
from lawbot_tools import build_articles as b

# ── Supplementary provision effective dates ─────────────────────────────


def expr(s, promulgated):
    return b.date_expr(b.DATE_EXPR.search(s), promulgated)


def test_date_expressions():
    assert expr('공포한 날부터', '2026-04-07') == '2026-04-07'
    # spacing as in the source (Enforcement Decree of the Labor Standards Act No. 29010)
    assert expr('공포 한 날', '2018-06-29') == '2018-06-29'
    assert expr('공포 후 8개월이 경과한 날부터', '2026-04-07') == '2026-12-08'
    assert expr('공포 후 6개월이 경과한 날부터', '2026-04-07') == '2026-10-08'
    assert expr('공포 후 1년이 경과한 날부터', '2026-06-09') == '2027-06-10'
    assert expr('2027년 1월 1일부터', '2026-04-07') == '2027-01-01'


def test_months_count_from_the_day_after_promulgation():
    """The first day is excluded: promulgated April 30 + 6 months -> November 1 (not October 31 = April 30 + 6 months + 1 day)."""
    assert expr('공포 후 6개월이 경과한 날부터', '2019-04-30') == '2019-11-01'
    # start date 1/31 + 1 month: there is no 2/31, so it expires at the end of February -> effective March 1
    assert expr('공포 후 1개월이 경과한 날부터', '2026-01-30') == '2026-03-01'
    assert expr('공포 후 1년이 경과한 날부터', '2027-02-28') == '2028-03-01'  # start date 3/1


def md(number, promulgated, effective, body, addendum=''):
    return (
        f"---\n제목: 시험법\n공포일자: {promulgated}\n공포번호: '{number}'\n시행일자: {effective}\n---\n\n"
        f'# 시험법\n\n{body}\n\n## 부칙\n\n{addendum}\n'
    )


ORDER = ['제1조', '제2조', '제3조', '제4조', '제5조', '제16조']
PROVISO = (
    '부칙 <제21533호,2026.4.7>\n\n\n제1조(시행일) 이 법은 공포 후 6개월이 경과한 날부터 시행한다. '
    '다만, 제2조, 제11장의 제목, 제3조부터 제4조까지 및 부칙 제16조제2항의 개정규정은 공포 후 8개월이 경과한 날부터 '
    '시행하고, 제5조제1항제2호ㆍ제3호의 개정규정은 2027년 1월 1일부터 시행한다.\n\n\n제2조(적용례) 생략\n'
)


def test_schedule_reads_proviso_articles_ranges_and_chapters():
    m = md('21533', '2026-04-07', '2026-10-08', '', PROVISO)
    s = b.schedule(m, b.front(m), ORDER, '2026-10-20')
    assert s.main == '2026-10-08'
    assert s.articles == {'제2조': '2026-12-08', '제3조': '2026-12-08', '제4조': '2026-12-08', '제5조': '2027-01-01'}
    assert s.chapter('제11장 노동감독관 등') == '2026-12-08'
    assert s.article('제1조') == '2026-10-08'
    assert s.article('제16조') == '2026-10-08'  # '부칙 제16조' is not a main-text article


def test_schedule_uses_own_addendum_only():
    """The file accumulates all past supplementary provisions; only those of this version's promulgation number are read."""
    older = '부칙 <제100호,2020.1.1>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다. 다만, 제1조의 개정규정은 2030년 1월 1일부터 시행한다.\n'
    m = md('21533', '2026-04-07', '2026-10-08', '', older + '\n' + PROVISO)
    assert b.schedule(m, b.front(m), ORDER).article('제1조') == '2026-10-08'


def test_schedule_takes_earliest_date_of_size_based_items():
    """'다음 각 호의 구분에 따른 날' (by workplace size): the earliest date on which the article first takes effect."""
    add = (
        '부칙 <제17862호,2021.1.5>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다. 다만, 제2조의 개정규정은 '
        '다음 각 호의 구분에 따른 날부터 시행한다.\n\n1. 상시 50명 이상: 공포 후 3개월이 경과한 날\n\n'
        '2. 상시 5명 이상 50명 미만: 2021년 7월 1일\n\n\n제2조(경과조치) 생략\n'
    )
    m = md('17862', '2021-01-05', '2021-01-05', '', add)
    assert b.schedule(m, b.front(m), ORDER).article('제2조') == '2021-04-06'


ORDER2 = ['제1조', '제2조', '제33조', '제33조의2', '제33조의3', '제53조', '제59조', '제110조', '제114조']


def sched(add, number='300', promulgated='2018-03-20', effective='2018-07-01', asof='2026-10-20'):
    m = md(number, promulgated, effective, '', add)
    return b.schedule(m, b.front(m), ORDER2, asof)


def test_schedule_reads_paragraphs_inside_article_one():
    """'제1조(시행일) ① … ② ○의 개정규정은 … ③ …': effective dates split into paragraphs are read too (Labor Standards Act No. 15513 form)."""
    add = (
        '부칙 <제300호,2018.3.20>\n\n제1조(시행일) ① 이 법은 2018년 7월 1일부터 시행한다. \n\n'
        '② 제2조제1항의 개정규정은 다음 각 호의 구분에 따른 날부터 시행한다. \n\n'
        '1. 상시 300명 이상: 2018년 7월 1일(제59조의 개정규정에 따라 특례를 적용받지 아니하게 되는 업종의 경우 2019년 7월 1일)\n\n'
        '2. 상시 50명 이상 300명 미만: 2020년 1월 1일\n\n'
        '③ 제53조제3항 및 제6항, 제110조제1호 및 제2호, 제114조제1호의 개정규정은 2021년 7월 1일부터 시행한다. '
        '다만, 제110조제1호의 개정규정 중 제59조제2항의 개정규정과 관련한 부분은 2018년 9월 1일부터 시행한다.\n\n\n'
        '제2조(유효기간 등) 생략\n'
    )
    s = sched(add)
    assert s.articles == {
        '제2조': '2018-07-01',
        '제53조': '2021-07-01',
        '제110조': '2021-07-01',
        '제114조': '2021-07-01',
    }
    assert s.article('제59조') == '2018-07-01'  # '…중 제59조제2항의 개정규정과 관련한 부분' is not a target


def test_schedule_old_paragraph_form_reads_only_the_effective_date_paragraph():
    """'①(시행일) … ②(적용례) ○의 개정규정은 … 적용한다': '개정규정' in application and transitional clauses is not an effective date."""
    add = (
        '부칙 <제300호,2007.1.26>\n\n①(시행일) 이 법은 2007년 7월 1일부터 시행한다. 다만, 제33조의2 내지 제33조의3의 개정규정은 '
        '2008년 1월 1일부터 시행하되, 별표1중 법 제82조의 적용에 관한 것은 2009년 1월 1일부터 시행한다.\n\n'
        '②(적용례) 제53조의 개정규정은 이 법 시행 후 최초로 발생한 경우부터 적용한다.\n'
    )
    s = sched(add, promulgated='2007-01-26', effective='2007-07-01')
    assert s.articles == {'제33조의2': '2008-01-01', '제33조의3': '2008-01-01'}  # '내지' range


def test_schedule_items_after_main_sentence_are_not_the_provisos():
    """'이 영의 시행일은 다음 각호와 같다. 다만, 별표 2의 개정규정은 공포한 날부터 시행한다. 1. …': the numbered list belongs to the main sentence."""
    add = (
        '부칙 <제300호,2003.12.11>\n\n①(시행일) 이 영의 시행일은 다음 각호와 같다. 다만, 별표 2의 개정규정은 공포한 날부터 '
        '시행한다.\n\n1. 상시 1천인 이상: 2004년 7월 1일\n\n2. 상시 20인 미만: 2011년을 초과하지 아니하는 기간 내에서 따로 '
        '대통령령이 정하는 날\n\n②(특례) 생략\n'
    )
    assert sched(add, promulgated='2003-12-11', effective='2003-12-11').articles == {}


def test_schedule_quoted_parts_and_unknown_dates():
    """Articles in quotes are not targets. Effective dates that cannot be resolved ('동법의 시행일', '대통령령으로 정하는 날') are UNKNOWN."""
    add = (
        '부칙 <제300호,2021.1.5>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다. 다만, 제53조의 개정규정 및 제110조제1호의 '
        '개정규정 중 "제59조"에 관한 부분은 공포 후 3개월이 경과한 날부터 시행하고, 제114조의 개정규정 중 「다른 법」에 관한 '
        '부분은 동법의 시행일부터 시행한다.\n\n\n제2조(경과조치) 생략\n'
    )
    s = sched(add, promulgated='2021-01-05', effective='2021-01-05')
    assert s.articles == {'제53조': '2021-04-06', '제110조': '2021-04-06', '제114조': b.UNKNOWN}


def test_schedule_targets_listed_in_items():
    """'다만, 다음 각 호의 부분은 각 호에서 정한 날부터 시행한다. 1. 제53조…의 개정규정 중 …: 날짜' (2021 form of the Enforcement Decree of the Labor Standards Act)."""
    add = (
        '부칙 <제300호,2021.3.30>\n\n이 영은 2021년 4월 6일부터 시행한다. 다만, 다음 각 호의 부분은 각 호에서 정한 날부터 '
        '시행한다.\n\n1. 제53조제1호 및 제110조제1항제8호의 개정규정 중 다음 각 목의 부분: 다음 각 목의 구분에 따라 정한 날\n\n'
        '가. 법 제51조의2제1항에 관한 부분: 2021년 7월 1일\n\n나. 법 제55조제2항 단서에 관한 부분: 2022년 1월 1일\n\n'
        '2. 제33조, 제59조제2호의2, 별표 7 제2호사목의 개정규정 중 상시 5명 이상 50명 미만의 사업에 관한 부분: 2021년 7월 1일\n'
    )
    s = sched(add, promulgated='2021-03-30', effective='2021-04-06')
    assert s.articles == {
        '제53조': '2021-07-01',
        '제110조': '2021-07-01',
        '제33조': '2021-07-01',
        '제59조': '2021-07-01',
    }


def test_schedule_part_of_article_waits_for_main_date():
    """'제74조제1항의 개정규정: 공포 후 4개월' with a main effective date of 1 year: the other paragraphs come a year later, so the whole article takes the main date.

    A whole article named in '제56조의 개정규정은 공포한 날부터' takes effect earlier than the main date
    (Labor Standards Act Nos. 20520 and 15513).
    """
    add = (
        '부칙 <제300호,2024.10.22>\n\n이 법은 공포 후 1년이 경과한 날부터 시행한다. 다만, 다음 각 호의 사항은 그 구분에 따른 날부터 '
        '시행한다.\n\n1. 제53조의 개정규정: 공포한 날\n\n2. 제74조제1항 및 제7항의 개정규정: 공포 후 4개월이 경과한 날\n'
    )
    s = sched(add, promulgated='2024-10-22', effective='2025-10-23')
    assert s.articles == {'제53조': '2024-10-22', '제74조': '2025-10-23'}


def test_schedule_fails_on_late_date_it_cannot_place():
    """An effective-date clause with a date after the reference date must not be skipped silently when its article cannot be read."""
    add = (
        '부칙 <제300호,2026.6.1>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다. 다만, 별표 3은 2027년 1월 1일부터 '
        '시행한다.\n\n\n제2조(경과조치) 생략\n'
    )
    with pytest.raises(ValueError, match='읽지 못했습니다'):
        sched(add, promulgated='2026-06-01', effective='2026-06-01')
    assert sched(add, promulgated='2026-06-01', effective='2026-06-01', asof='2028-01-01').main == '2026-06-01'


def test_date_expression_years_and_months():
    """'공포 후 1년 6개월이 경과한 날' = 18 months (Act on Long-Term Care Insurance for Senior Citizens No. 18610)."""
    assert expr('공포 후 1년 6개월이 경과한 날부터', '2021-12-21') == '2023-06-22'


def test_schedule_skips_articles_of_another_amending_law():
    """'법률 제9911호 ○○법 일부개정법률 제21조의 개정규정' is an article of another amending act, not Article 21 of this act (Framework Act on National Taxes No. 21212)."""
    add = (
        '부칙 <제300호,2025.12.23>\n\n제1조(시행일) 이 법은 2026년 1월 1일부터 시행한다. 다만, 제53조의 개정규정은 '
        '2026년 7월 1일부터 시행하고, 법률 제9911호 시험법 일부개정법률 제53조의 개정규정은 법률 제9346호 다른법 폐지법률의 '
        '시행일부터 시행한다.\n\n\n제2조(경과조치) 생략\n'
    )
    s = sched(add, promulgated='2025-12-23', effective='2026-01-01', asof='2026-11-03')
    assert s.articles == {'제53조': '2026-07-01'}


def test_schedule_of_another_laws_addendum_uses_the_front_matter_date():
    """Articles named in '부칙(정부조직법) <제21065호>' of an amendment by another act belong to that act; this act uses only the heading's effective date (Income Tax Act)."""
    add = (
        '부칙(정부조직법) <제300호,2025.10.1>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다. 다만, 다음 각 호의 개정규정은 '
        '해당 호에서 정하는 날부터 시행한다.\n\n1. 다음 각 목의 개정규정은 2026년 1월 2일부터 시행한다.\n\n'
        '가. 제2조제4항 및 제53조의 개정규정\n\n2. 제110조의 개정규정: 대통령령으로 정하는 날\n\n\n제2조(다른 법률의 개정) 생략\n'
    )
    s = sched(add, promulgated='2025-10-01', effective='2025-10-01', asof='2025-11-03')
    assert (s.main, s.articles) == ('2025-10-01', {})


def test_schedule_reads_dates_given_to_an_earlier_amendment_of_the_same_document():
    """'대통령령 제32516호 소득세법 시행령 일부개정령 제216조의4의 개정규정: 2027년 1월 1일' (supplementary provision of No. 35349).

    This amendment re-amends an article set by an earlier amendment of the same document and sets its effective
    date, so the date applies to this document's article. Amending acts of other documents, or entries without a
    date, are skipped.
    """
    add = (
        '부칙 <제300호,2025.2.28>\n\n제1조(시행일) 이 영은 공포한 날부터 시행한다. 다만, 다음 각 호의 개정규정은 해당 호에서 정하는 날부터 '
        '시행한다.\n\n1. 대통령령 제200호 시험법 일부개정령 제53조의 개정규정: 2027년 1월 1일\n\n'
        '2. 대통령령 제200호 시험법 일부개정령(대통령령 제250호 시험법 일부개정령에 따라 개정된 내용을 포함한다) 제59조의 개정규정: '
        '2027년 1월 1일\n\n3. 법률 제77호 다른법 일부개정법률 제110조의 개정규정: 2027년 1월 1일\n\n\n제2조(경과조치) 생략\n'
    )
    s = sched(add, promulgated='2025-02-28', effective='2025-02-28', asof='2026-11-03')
    assert s.articles == {'제53조': '2027-01-01', '제59조': '2027-01-01'}


def test_schedule_reads_each_item_when_the_proviso_names_no_article():
    """'다만, 다음 각 호의 개정규정은 해당 호에서 정하는 날부터': each item has its own targets and date.

    An item naming only appended tables or forms dates those tables
    (Enforcement Decree of the National Health Insurance Act No. 36675, Enforcement Rule of the Income Tax Act No. 22).
    """
    add = (
        '부칙 <제300호,2026.9.15>\n\n제1조(시행일) 이 영은 2026년 10월 1일부터 시행한다. 다만, 다음 각 호의 개정규정은 '
        '해당 호에서 정하는 날부터 시행한다.\n\n1. 제53조 및 별표 4의3 제1호너목의2의 개정규정: 2026년 12월 24일\n\n'
        '2. 별표 2 제5호의2의 개정규정: 2027년 1월 1일\n\n3. 별지 제24호서식 부표의 개정규정: 2027년 1월 1일\n\n\n'
        '제2조(경과조치) 생략\n'
    )
    s = sched(add, promulgated='2026-09-15', effective='2026-10-01', asof='2026-11-03')
    assert s.articles == {'제53조': '2026-12-24'}
    # even without '개정규정' in an item, read each item when the sentence says '다음 각 호의 개정규정' (Income Tax Act No. 21221)
    add = (
        '부칙 <제300호,2025.12.23>\n\n제1조(시행일) 이 법은 2026년 1월 1일부터 시행한다. 다만, 다음 각 호의 개정규정은 '
        '해당 호에서 정하는 날부터 시행한다.\n\n1. 제53조제1항ㆍ제2항(제2호나목으로 한정한다) 및 제110조제8항부터 제11항까지: '
        '2026년 7월 1일\n\n2. 제2조 및 제33조부터 제33조의3까지: 2027년 1월 1일\n\n\n제2조(경과조치) 생략\n'
    )
    s = sched(add, promulgated='2025-12-23', effective='2026-01-01', asof='2026-11-03')
    assert s.articles == {
        '제53조': '2026-07-01',
        '제110조': '2026-07-01',
        '제2조': '2027-01-01',
        '제33조': '2027-01-01',
        '제33조의2': '2027-01-01',
        '제33조의3': '2027-01-01',
    }


# ── Main text parsing ───────────────────────────────────────────────────

BODY1 = """## 제1장 총칙 <개정 2020.1.1>

##### 제1조 (목적)

이 법은 시험을 목적으로 한다.

##### 제2조 (정의)

**①** 근로자란 사람이다. <개정 2020.1.1>

## 제2장 근로계약

### 제1절 계약

##### 제3조

삭제 <2020.1.1>"""


def test_parse_reads_chapter_section_title_and_cleans_text():
    arts = b.parse(md('100', '2020-01-01', '2020-01-01', BODY1))
    assert [(a['no'], a['title'], a['chapter']) for a in arts] == [
        ('제1조', '목적', '제1장 총칙'),
        ('제2조', '정의', '제1장 총칙'),
        ('제3조', None, '제2장 근로계약 제1절 계약'),
    ]
    assert arts[1]['text'] == '① 근로자란 사람이다. <개정 2020.1.1>'
    assert arts[2]['text'] == '삭제 <2020.1.1>'


def test_squash_ignores_whitespace_and_effective_date_notes():
    a = '① 본문이다.\n[시행일] 제2조의 개정규정은 다음 각 호의 구분에 따른 날부터 시행한다.\n1. 상시 300명 이상: 2018년 7월 1일'
    assert b.squash(a) == b.squash('①  본문이다.')
    assert b.squash('4. 삭제 <2026.4.7>') == b.squash('4. 삭제<2026.4.7>')
    assert b.squash('본문이다.') != b.squash('본문이었다.')


# ── Per-article effective dates (temporary git repository) ─────────────

PATH = 'kr/시험법/법률.md'


def article(no, title, text):
    return f'##### {no}' + (f' ({title})' if title else '') + f'\n\n{text}\n'


def make_repo(tmp_path, versions):
    """``versions``: [(promulgation date, promulgation number, effective date, text, supplementary provisions[, amendment type])], oldest first. Commit date = promulgation date."""
    repo = tmp_path / 'legalize'
    (repo / 'kr/시험법').mkdir(parents=True)
    env = {
        **os.environ,
        'GIT_AUTHOR_NAME': 't',
        'GIT_AUTHOR_EMAIL': 't@t',
        'GIT_COMMITTER_NAME': 't',
        'GIT_COMMITTER_EMAIL': 't@t',
    }
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    addenda = ''
    for i, (date, number, effective, body, add, *kind) in enumerate(versions):
        addenda = (
            add(addenda) if callable(add) else addenda + add
        )  # accumulated supplementary provisions are amended when a later act amends an older provision
        kind = kind[0] if kind else '제정' if i == 0 else '일부개정'
        (repo / PATH).write_text(md(number, date, effective, body, addenda), encoding='utf-8')
        stamp = f'{date}T03:00:00Z'
        subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
        subprocess.run(
            ['git', '-C', str(repo), 'commit', '-qm', f'법률: 시험법 ({kind})'],
            check=True,
            env={**env, 'GIT_AUTHOR_DATE': stamp, 'GIT_COMMITTER_DATE': stamp},
        )
    r = b.Repo(repo)
    r.load_history([PATH])
    return r


V1 = (
    article('제1조', '목적', '처음 목적')
    + article('제2조', '정의', '처음 정의')
    + article('제3조', '벌칙', '처음 벌칙')
)
ADD2 = (
    '부칙 <제200호,2026.4.7>\n\n제1조(시행일) 이 법은 공포 후 6개월이 경과한 날부터 시행한다. '
    '다만, 제2조 및 제4조의 개정규정은 2027년 1월 1일부터 시행한다.\n\n\n제2조(경과조치) 생략\n\n'
)
V2 = (
    article('제1조', '목적', '바뀐 목적 <개정 2026.4.7>')
    + article('제2조', '정의', '시행 전 정의 <개정 2026.4.7>')
    + article('제3조', '벌칙', '처음 벌칙')
    + article('제4조', '신설', '시행 전 신설 <신설 2026.4.7>')
)


def test_in_force_composes_articles_by_their_own_effective_date(tmp_path):
    repo = make_repo(
        tmp_path,
        [
            ('2020-01-01', '100', '2020-01-01', V1, '부칙 <제100호,2020.1.1>\n\n이 법은 공포한 날부터 시행한다.\n\n'),
            ('2026-04-07', '200', '2026-10-08', V2, ADD2),
        ],
    )
    arts, used = b.in_force(repo, PATH, '2026-10-20')
    got = {a['no']: (a['text'], a['eff']) for a in arts}
    assert got == {
        '제1조': ('바뀐 목적 <개정 2026.4.7>', '2026-10-08'),  # past the main effective date -> new text
        '제2조': ('처음 정의', '2020-01-01'),  # before the proviso's effective date -> previous text
        '제3조': ('처음 벌칙', '2020-01-01'),
    }  # there is no Article 4 (added before taking effect)
    assert used[-1]['시행 전'] == 2
    # articles and their effective dates
    assert used[-1]['pending'] == [('제2조', '2027-01-01'), ('제4조', '2027-01-01')]
    later = {a['no']: a['text'] for a in b.in_force(repo, PATH, '2027-01-01')[0]}
    assert later['제2조'] == '시행 전 정의 <개정 2026.4.7>' and '제4조' in later


def test_commits_since_lists_amendments_after_source_ref(tmp_path):
    """Amendments that arrived after the manifest's source.ref: commit, promulgation date and number, effective date. None when the ref is not in the clone."""
    repo = make_repo(
        tmp_path,
        [
            ('2020-01-01', '100', '2020-01-01', V1, ''),
            ('2026-04-07', '200', '2026-10-08', V2, ADD2),
        ],
    )
    first = repo.history[PATH][-1][0]
    got = b.commits_since(repo, first, {'시험법': PATH})
    assert [(c['doc'], c['date'], c['공포번호'], c['시행일자']) for c in got] == [
        ('시험법', '2026-04-07', '200', '2026-10-08')
    ]
    assert got[0]['subject'] == '법률: 시험법 (일부개정)'
    assert b.commits_since(repo, repo.head(), {'시험법': PATH}) == []
    assert b.commits_since(repo, 'f' * 40, {'시험법': PATH}) is None
    assert b.commits_since(repo, None, {'시험법': PATH}) is None


def test_in_force_ignores_format_only_change_of_a_pending_article(tmp_path):
    """A version that only changes whitespace of an article with a pending amendment keeps the previous text.

    Without a pending amendment it follows the formatting change but keeps the effective date.
    """
    v3 = V2.replace('시행 전 정의 <개정', '시행 전 정의<개정').replace('처음 벌칙', '처음  벌칙')
    repo = make_repo(
        tmp_path,
        [
            ('2020-01-01', '100', '2020-01-01', V1, ''),
            ('2026-04-07', '200', '2026-10-08', V2, ADD2),
            ('2026-08-04', '300', '2026-10-02', v3, '부칙 <제300호,2026.8.4>\n\n이 법은 공포한 날부터 시행한다.\n\n'),
        ],
    )
    got = {a['no']: (a['text'], a['eff']) for a in b.in_force(repo, PATH, '2026-10-20')[0]}
    assert got['제2조'] == ('처음 정의', '2020-01-01')
    assert got['제3조'] == ('처음  벌칙', '2020-01-01')


def test_in_force_marks_a_pending_article_amended_again(tmp_path):
    """When a later amendment changes an article that still has a pending amendment, it cannot be split per article.

    The latest text is flagged as mixing in content not yet in effect; the flag disappears once the date passes.
    """
    v3 = V2.replace('시행 전 정의', '다시 바뀐 정의')
    repo = make_repo(
        tmp_path,
        [
            ('2020-01-01', '100', '2020-01-01', V1, ''),
            ('2026-04-07', '200', '2026-10-08', V2, ADD2),
            ('2026-08-04', '300', '2026-08-04', v3, '부칙 <제300호,2026.8.4>\n\n이 법은 공포한 날부터 시행한다.\n\n'),
        ],
    )
    arts, used = b.in_force(repo, PATH, '2026-10-20')
    got = {a['no']: (a['text'], a['eff']) for a in arts}
    assert got['제2조'] == (
        '다시 바뀐 정의 <개정 2026.4.7>\n[주의: 2027.1.1. 시행 예정인 개정 내용이 함께 들어 있음]',
        '2026-08-04',
    )
    assert used[-1]['mixed'] == [('제2조', ['2027-01-01'])]
    later = {a['no']: a['text'] for a in b.in_force(repo, PATH, '2027-01-01')[0]}
    assert later['제2조'] == '다시 바뀐 정의 <개정 2026.4.7>'


def test_in_force_starts_from_the_last_full_revision(tmp_path):
    """A full revision rewrites the whole text, so earlier versions are not combined (they may contain amendments that cannot be combined).

    Articles left unchanged by the full revision also take its effective date.
    """
    v3 = V2.replace('시행 전 정의', '다시 바뀐 정의')
    v4 = (
        article('제1조', '목적', '새 목적')
        + article('제2조', '정의', '새 정의')
        + article('제3조', '벌칙', '처음 벌칙')
    )
    full = '부칙 <제400호,2026.9.1>\n\n이 법은 2026년 10월 1일부터 시행한다.\n\n'
    repo = make_repo(
        tmp_path,
        [
            ('2020-01-01', '100', '2020-01-01', V1, ''),
            ('2026-04-07', '200', '2026-10-08', V2, ADD2),
            ('2026-08-04', '300', '2026-08-04', v3, '부칙 <제300호,2026.8.4>\n\n이 법은 공포한 날부터 시행한다.\n\n'),
            ('2026-09-01', '400', '2026-10-01', v4, full, '전부개정'),
        ],
    )
    got = {a['no']: (a['text'], a['eff']) for a in b.in_force(repo, PATH, '2026-10-20')[0]}
    assert got == {
        '제1조': ('새 목적', '2026-10-01'),
        '제2조': ('새 정의', '2026-10-01'),
        '제3조': ('처음 벌칙', '2026-10-01'),
    }
    # before a full revision takes effect: start from the earlier version
    before = {a['no']: a['text'] for a in b.in_force(repo, PATH, '2026-08-31')[0]}
    assert before['제2조'].startswith('다시 바뀐 정의')


def test_in_force_reads_addenda_as_later_amended(tmp_path):
    """A later act amends the effective date in an older supplementary provision (Income Tax Act No. 17757: virtual asset taxation 2022 -> 2027).

    Supplementary provisions are read from the reference-date version file (with later amendments applied), and
    '<개정 …>' markers inside them are dropped when splitting sentences.
    """
    v2 = V1 + article('제4조', '신설', '시행이 미뤄진 신설 <신설 2020.12.29>')
    add2 = (
        '부칙 <제200호,2020.12.29>\n\n제1조(시행일) 이 법은 2021년 1월 1일부터 시행한다. 다만, 다음 각 호의 개정규정은 '
        '각 호의 구분에 따른 날부터 시행한다.\n\n1. 제4조의 개정규정: 2022년 1월 1일\n\n\n제2조(경과조치) 생략\n\n'
    )

    def postpone(addenda):
        later = addenda.replace(
            '시행한다.\n\n1. 제4조의 개정규정: 2022년 1월 1일',
            '시행한다. <개정 2021.12.8>\n\n1. 제4조의 개정규정: 2027년 1월 1일',
        )
        return later + '부칙 <제300호,2021.12.8>\n\n이 법은 공포한 날부터 시행한다.\n\n'

    repo = make_repo(
        tmp_path,
        [
            ('2020-01-01', '100', '2020-01-01', V1, ''),
            ('2020-12-29', '200', '2021-01-01', v2, add2),
            ('2021-12-08', '300', '2021-12-08', v2, postpone),
        ],
    )
    assert '제4조' not in {a['no'] for a in b.in_force(repo, PATH, '2026-11-03')[0]}  # postponed to take effect in 2027
    later = {a['no']: (a['text'], a['eff']) for a in b.in_force(repo, PATH, '2027-01-01')[0]}
    assert later['제4조'] == ('시행이 미뤄진 신설 <신설 2020.12.29>', '2027-01-01')


def test_in_force_other_law_change_to_a_pending_article_waits_with_it(tmp_path):
    """'시행일이 도래하지 아니한 법률을 개정한 부분은 각각 해당 법률의 시행일부터' in another act's supplementary provision.

    If a pending amendment re-creates an article that is currently deleted, changes to that article amend
    content not yet in effect, so they wait with that amendment (Enforcement Decree of the Income Tax Act
    Article 216-4, Government Organization Act No. 35947). Articles with text currently in effect cannot be
    split by the part changed, so they keep the warning flag as before.
    """
    v1 = V1.replace(article('제2조', '정의', '처음 정의'), article('제2조', None, '삭제 <2019.1.1>'))
    v2 = V2.replace(article('제3조', '벌칙', '처음 벌칙'), article('제3조', '벌칙', '시행 전 벌칙 <개정 2026.4.7>'))
    add2 = ADD2.replace('제2조 및 제4조의 개정규정', '제2조, 제3조 및 제4조의 개정규정')
    v3 = v2.replace('시행 전 정의', '부처 이름만 바뀐 시행 전 정의').replace('시행 전 벌칙', '부처 이름만 바뀐 벌칙')
    other = (
        '부칙(정부조직법) <제300호,2026.8.4>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다. 다만, 부칙 제2조에 따라 개정되는 법률 중 '
        '이 법 시행 전에 공포되었으나 시행일이 도래하지 아니한 법률을 개정한 부분은 각각 해당 법률의 시행일부터 시행한다.\n\n'
        '제2조(다른 법률의 개정) 생략\n\n'
    )
    repo = make_repo(
        tmp_path,
        [
            ('2020-01-01', '100', '2020-01-01', v1, ''),
            ('2026-04-07', '200', '2026-10-08', v2, add2),
            ('2026-08-04', '300', '2026-08-04', v3, other, '타법개정'),
        ],
    )
    arts, used = b.in_force(repo, PATH, '2026-10-20')
    got = {a['no']: a['text'] for a in arts}
    assert got['제2조'] == '삭제 <2019.1.1>'  # waits together with the amendment not yet in effect
    assert got['제3조'].startswith('부처 이름만 바뀐 벌칙') and '[주의:' in got['제3조']  # has text currently in effect
    assert ('제2조', '2027-01-01') in used[-1]['pending'] and [no for no, _ in used[-1]['mixed']] == ['제3조']
    later = {a['no']: a['text'] for a in b.in_force(repo, PATH, '2027-01-01')[0]}
    assert later['제2조'] == '부처 이름만 바뀐 시행 전 정의 <개정 2026.4.7>'
    # decree form (No. 35947 '부칙(재정경제부 직제)'): '도래하지 않은 대통령령을 개정한 부분은 각각 해당 대통령령의 시행일부터'
    decree = '…이 영 시행 전에 공포되었으나 시행일이 도래하지 않은 대통령령을 개정한 부분은 각각 해당 대통령령의 시행일부터 시행한다.'
    assert b.FOLLOWS_PENDING.search(re.sub(r'\s+', '', decree))


UNKNOWN_ADD = (
    '부칙 <제300호,2026.6.1>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다. 다만, 제3조의 개정규정은 대통령령으로 정하는 날부터 '
    '시행한다.\n\n\n제2조(경과조치) 생략\n\n'
)


def test_in_force_fails_when_current_text_has_unknown_effective_date(tmp_path):
    v2 = V1.replace('처음 벌칙', '날짜 모를 벌칙')
    repo = make_repo(
        tmp_path, [('2020-01-01', '100', '2020-01-01', V1, ''), ('2026-06-01', '300', '2026-06-01', v2, UNKNOWN_ADD)]
    )
    with pytest.raises(ValueError, match='날짜로 읽을 수 없는'):
        b.in_force(repo, PATH, '2026-10-20')


def test_in_force_accepts_unknown_date_superseded_by_later_amendment(tmp_path):
    v2 = V1.replace('처음 벌칙', '날짜 모를 벌칙')
    v3 = V1.replace('처음 벌칙', '다시 바뀐 벌칙')
    repo = make_repo(
        tmp_path,
        [
            ('2020-01-01', '100', '2020-01-01', V1, ''),
            ('2026-06-01', '300', '2026-06-01', v2, UNKNOWN_ADD),
            ('2026-08-01', '400', '2026-08-01', v3, '부칙 <제400호,2026.8.1>\n\n이 법은 공포한 날부터 시행한다.\n\n'),
        ],
    )
    got = {a['no']: (a['text'], a['eff']) for a in b.in_force(repo, PATH, '2026-10-20')[0]}
    assert got['제3조'] == ('다시 바뀐 벌칙', '2026-08-01')


# ── Validity periods ───────────────────────────────────────────────────


def test_expiry_clauses_read_article_and_paragraphs():
    add = (
        '제1조(시행일) 생략\n\n제2조(유효기간 등) 제53조제3항 및 제6항의 개정규정은 2022년 12월 31일까지 효력을 가진다.\n\n'
        '제3조 (유효기간) 제16조의 개정규정은 2007년 6월 30일까지 효력을 가진다.\n\n'
        # neither an amendment provision nor a validity-period article
        '제4조(경과조치) 종전의 최저임금은 1994년 8월 31일까지 효력을 가진다.\n'
    )
    assert b.expiry_clauses(add) == ([('제53조', [3, 6], '2022-12-31'), ('제16조', [], '2007-06-30')], [])


def test_expiry_clauses_do_not_expand_a_qualified_target_to_the_entire_article():
    addendum = (
        '제2조(유효기간) 제1조(제3호 및 별지 제4호서식에 관한 부분으로 한정한다), '
        '제2조제2항 및 제3조의 개정규정은 2020년 12월 31일까지 효력을 가진다.'
    )
    clauses, unhandled = b.expiry_clauses(addendum)
    assert clauses == [('제2조', [2], '2020-12-31'), ('제3조', [], '2020-12-31')]
    assert len(unhandled) == 1 and '제1조(제3호' in unhandled[0]


def test_expiry_reads_all_paragraphs_of_a_title_containing_expiry():
    addendum = (
        '제2조(지원의 유효기간) ① 제3조 및 제4조의 개정 규정은\n2020년 12월 31일까지 그 효력을 가진다.\n\n'
        '② 제5조제2항의 개정규정은 2021년 12월 31일까지 효력을 가진다.\n\n'
        '제3조(적용례) 제6조의 개정규정은 2020년 12월 31일까지 효력을 가진다.'
    )
    assert b.expiry_clauses(addendum) == (
        [('제3조', [], '2020-12-31'), ('제4조', [], '2020-12-31'), ('제5조', [2], '2021-12-31')],
        ['제3조 제6조의 개정규정은 2020년 12월 31일까지 효력을 가진다.'],
    )


def test_expiry_reports_amended_provisions_without_an_expiry_heading():
    deadline = '제151조제1항제4호의 개정규정은 2026년 12월 31일까지 효력을 가진다.'
    other = '① 제6조의 개정 규정은 다음 각 호에서 정한 날까지 그 효력을 갖는다.'
    addendum = (
        f'제1조의2(적용시한) {deadline} <개정 2024.12.31>\n'
        f'제2조(지원) {other}\n'
        '② 종전의 규정은 2026년 12월 31일까지 효력을 가진다.\n'
        '제3조(경과조치) 종전의 감면은 2026년 12월 31일까지 그 효력을 갖는다.'
    )
    assert b.expiry_clauses(addendum) == ([], [f'제1조의2 {deadline}', f'제2조 {other}'])


def test_expiry_reports_dates_in_items_relative_dates_and_partial_targets():
    addendum = (
        '제2조(지원의 유효기간) ① 제1조의 개정규정은 다음 각 호의 구분에 따른 날까지 효력을 가진다.\n'
        '1. 소규모 사업장: 2020년 12월 31일\n\n'
        '② 제2조의 개정규정은 시행일부터 2년간 효력을 가진다.\n\n'
        '③ 제3조제1항 단서, 제4조제1항 본문, 제5조제1항 후단 및 제6조제1항제2호의 개정규정은 '
        '2020년 12월 31일까지 효력을 가진다.'
    )
    clauses, unhandled = b.expiry_clauses(addendum)
    assert clauses == []
    assert len(unhandled) == 3
    assert '다음 각 호' in unhandled[0]
    assert '시행일부터 2년간' in unhandled[1]
    assert '제3조제1항 단서' in unhandled[2]


def test_expiry_reports_qualified_ranges_and_external_articles_without_applying_them():
    addendum = (
        '제2조(유효기간) ① 제1조부터 제3조까지의 개정규정은 2020년 12월 31일까지 효력을 가진다.\n'
        '② 제2조 및 「다른 법」 제3조의 개정규정은 2020년 12월 31일까지 효력을 가진다.'
    )
    clauses, unhandled = b.expiry_clauses(addendum)
    assert clauses == []
    assert len(unhandled) == 2


def test_expiry_compares_titles_for_articles_and_text_for_paragraphs():
    first = (
        article('제1조', '제목', '① 첫째 항.\n② 한시 규정.')
        + article('제2조', '제목', '한시 조문.')
        + article('제3조', '제목', '계속 남아 있는 한시 조문.')
        + article('제4조', '제목', '① 첫째 항.\n② 계속 남아 있는 한시 규정.\n1. 한시 규정의 세부 내용')
        + article('제5조', '제목', '① 첫째 항.\n② 교체하기 전의 한시 규정.')
        + article('제6조', '이전 제도', '다시 쓰이는 번호의 조문.')
    )
    addendum = (
        '부칙 <제100호,2020.1.1>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다.\n\n'
        '제2조(유효기간) 제1조제2항, 제2조, 제3조, 제4조제2항, 제5조제2항 및 제6조의 개정규정은 '
        '2020년 12월 31일까지 효력을 가진다.'
    )
    second = (
        article('제1조', '제목', '항 구분이 없는 개정 본문.')
        + article('제2조', '제목', '다시 개정된 본문.')
        + article('제3조', '제목', '계속 남아 있는 한시 조문.')
        + article('제4조', '제목', '① 개정된 첫째 항.\n② 계속 남아 있는 한시 규정.\n1. 한시 규정의 세부 내용')
        + article('제5조', '제목', '① 첫째 항.\n② 다시 개정된 둘째 항.')
        + article('제6조', '새 제도', '다시 쓰이는 번호의 조문.')
    )
    history = [('a' * 40, '2020-01-01', '제정'), ('b' * 40, '2021-01-01', '일부개정')]
    documents = [
        md('100', '2020-01-01', '2020-01-01', first, addendum),
        md('200', '2021-01-01', '2021-01-01', second, addendum),
    ]
    articles, _ = b._compose_history(PATH, '2026-11-03', history, documents)
    got = {row['no']: row for row in articles}
    assert got['제1조']['text'] == '항 구분이 없는 개정 본문.'
    assert got['제2조']['expired']
    assert not got['제6조'].get('expired')
    assert got['제3조']['expired']
    assert got['제4조']['text'].endswith('1. 한시 규정의 세부 내용 [실효: 2020.12.31.까지 유효]')
    assert got['제5조']['text'].endswith('② 다시 개정된 둘째 항.')


def test_expire_marks_paragraphs_and_deletes_whole_articles():
    text = '① 첫째 항.\n② 둘째 항.\n1. 호 하나\n2. 대상 근로자의 범위\n③ 셋째 항. <신설 2018.3.20>'
    arts = [{'no': '제53조', 'text': text}, {'no': '제16조', 'text': '본문'}, {'no': '제9조', 'text': '① 항.'}]
    exp = [
        ('제53조', [2, 3], '2022-12-31', arts[0].copy()),
        ('제16조', [], '2007-06-30', arts[1].copy()),
        ('제9조', [1], '2030-01-01', arts[2].copy()),
    ]
    b.expire(arts, exp, '2026-10-20', 'kr/시험법/법률.md')
    assert arts[0]['text'] == (
        '① 첫째 항.\n② 둘째 항.\n1. 호 하나\n2. 대상 근로자의 범위 [실효: 2022.12.31.까지 유효]\n'
        '③ 셋째 항. <신설 2018.3.20> [실효: 2022.12.31.까지 유효]'
    )
    assert arts[1].get('expired') is True
    assert arts[2] == {'no': '제9조', 'text': '① 항.'}  # still valid
    with pytest.raises(ValueError, match='찾지 못했습니다'):
        article = {'no': '제1조', 'text': '① 항.'}
        b.expire([article], [('제1조', [4], '2020-01-01', article.copy())], '2026-10-20', 'x')


# ── Finding files ──────────────────────────────────────────────────────


def commit(repo, files, date, subject):
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding='utf-8')
    stamp = f'{date}T03:00:00Z'
    env = {
        **os.environ,
        'GIT_AUTHOR_NAME': 't',
        'GIT_AUTHOR_EMAIL': 't@t',
        'GIT_COMMITTER_NAME': 't',
        'GIT_COMMITTER_EMAIL': 't@t',
        'GIT_AUTHOR_DATE': stamp,
        'GIT_COMMITTER_DATE': stamp,
    }
    subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True)
    subprocess.run(['git', '-C', str(repo), 'commit', '-qm', subject], check=True, env=env)


@pytest.fixture
def blob_clones(tmp_path, monkeypatch):
    source, remote = tmp_path / 'source', tmp_path / 'remote.git'
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    laws = ['시험법', '검증법']
    entries = tuple(
        law_scope.LawScope(name=law, folder=law, category=1, keywords=(law,), decrees=('시행령', '시행규칙'))
        for law in laws
    )
    monkeypatch.setattr(law_scope, 'load_law_scope', lambda: entries)
    monkeypatch.setattr(b, 'v4_laws', lambda: laws)
    paths = {b.doc_name(law, kind): f'kr/{law}/{kind} 원문.md' for law in laws for kind in b.KINDS}
    for i, change in enumerate(('제정', '일부개정', '전부개정', '일부개정', '전부개정')):
        date = f'{2020 + i}-01-01'
        effective = date if i < 4 else '2027-01-01'
        commit(
            source,
            {
                path: md(str(100 + i), date, effective, article('제1조', '목적', f'{doc} 본문 {i}')).replace(
                    '시험법', doc
                )
                for doc, path in paths.items()
            },
            date,
            f'법령 묶음 ({change})',
        )
    subprocess.run(['git', 'clone', '-q', '--bare', str(source), str(remote)], check=True)
    origin = b.Repo(remote)
    origin.git('config', 'uploadpack.allowFilter', 'true')
    origin.git('config', 'uploadpack.allowAnySHA1InWant', 'true')
    partial, full = tmp_path / 'partial.git', tmp_path / 'full.git'
    for target, options in ((partial, ['--filter=blob:none']), (full, [])):
        subprocess.run(['git', 'clone', '-q', '--bare', *options, remote.as_uri(), str(target)], check=True)
    monkeypatch.setenv('GIT_TRACE2_EVENT', str(tmp_path / 'trace.jsonl'))
    monkeypatch.setenv('GIT_TRACE_PACKET', str(tmp_path / 'packet.log'))
    monkeypatch.setenv('LC_ALL', 'C')
    return b.Repo(partial), b.Repo(full), paths


def traced_fetches(tmp_path):
    trace = tmp_path / 'trace.jsonl'
    if not trace.exists():
        return []
    events = (json.loads(line) for line in trace.read_text().splitlines())
    return [event['argv'] for event in events if event['event'] == 'start' and 'fetch' in event['argv']]


def test_show_many_batches_twenty_missing_blobs(blob_clones, tmp_path):
    partial, full, paths = blob_clones
    items = [(sha, path) for sha in full.git('rev-list', 'HEAD').splitlines() for path in paths.values()][:20]
    expected = full.show_many(items)
    assert len(set(expected)) == 20 and traced_fetches(tmp_path) == []
    assert partial.show_many(items) == expected
    assert len(traced_fetches(tmp_path)) == 1
    assert partial.show_many(items[::-1]) == expected[::-1]
    assert b.Repo(partial.path).show_many(items) == expected
    assert len(traced_fetches(tmp_path)) == 1


def test_prefetch_requests_only_missing_oids_once(blob_clones, tmp_path):
    partial, full, paths = blob_clones
    first, second, third = list(paths.values())[:3]
    partial.show('HEAD', first)
    fetch_count = len(traced_fetches(tmp_path))
    packet = tmp_path / 'packet.log'
    offset = packet.stat().st_size
    items = [('HEAD', first), ('HEAD', second), (full.head(), second), ('HEAD', third)]
    assert b.Repo(partial.path).show_many(items) == full.show_many(items)
    assert len(traced_fetches(tmp_path)) - fetch_count == 1
    wants = re.findall(rb'fetch> want ([0-9a-f]+)', packet.read_bytes()[offset:])
    assert wants == [full.git('rev-parse', f'HEAD:{path}').strip().encode() for path in (second, third)]


def test_prefetch_failure_keeps_cause_without_fallback(blob_clones, tmp_path):
    partial, _, paths = blob_clones
    partial.git('remote', 'set-url', 'origin', (tmp_path / 'missing-origin.git').as_uri())
    with pytest.raises(RuntimeError, match='blob 사전 수신 실패') as error:
        partial.show_many([('HEAD', path) for path in paths.values()])
    assert 'missing-origin.git' in str(error.value)
    assert isinstance(error.value.__cause__, subprocess.CalledProcessError)
    assert len(traced_fetches(tmp_path)) == 1


def test_prefetch_reports_a_missing_path_without_fetching(blob_clones, tmp_path):
    partial, _, paths = blob_clones
    with pytest.raises(FileNotFoundError, match=r'HEAD:absent\.md'):
        partial.show_many([('HEAD', next(iter(paths.values()))), ('HEAD', 'absent.md')])
    assert traced_fetches(tmp_path) == []


def test_cat_file_does_not_lazy_fetch_if_prefetch_did_not_fill_objects(blob_clones, tmp_path, monkeypatch):
    partial, _, paths = blob_clones
    run = subprocess.run
    calls = []

    def empty_fetch(args, **kwargs):
        if 'fetch' in args:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, '', '')
        return run(args, **kwargs)

    monkeypatch.setattr(subprocess, 'run', empty_fetch)
    with pytest.raises(FileNotFoundError, match='HEAD:kr/'):
        partial.show_many([('HEAD', path) for path in paths.values()])
    assert len(calls) == 1 and traced_fetches(tmp_path) == []


def test_build_batches_relevant_history_and_keeps_bytes(blob_clones, tmp_path):
    partial, full, paths = blob_clones
    asof = '2026-11-08'
    expected = b.build(full.path, asof)
    assert traced_fetches(tmp_path) == []
    assert b.build(partial.path, asof) == expected
    assert len(traced_fetches(tmp_path)) == 3
    old_oid = full.git('rev-parse', f'HEAD~3:{next(iter(paths.values()))}').strip()
    assert old_oid.encode() not in (tmp_path / 'packet.log').read_bytes()


def test_commits_since_batches_and_keeps_report(blob_clones, tmp_path):
    partial, full, paths = blob_clones
    ref = full.git('rev-parse', 'HEAD~4').strip()
    expected = b.commits_since(full, ref, paths)
    assert len(expected) == 24 and traced_fetches(tmp_path) == []
    assert b.commits_since(partial, ref, paths) == expected
    assert len(traced_fetches(tmp_path)) == 1


def test_find_files_skips_repealed_file_with_the_same_title(tmp_path, monkeypatch):
    """Two files with the same title, as in the Labor Standards Act folder: skip 법률.md, ended by the 1997 '(폐지)' commit, and use 법률(법률).md."""
    entry = law_scope.LawScope(
        name='근로기준법',
        folder='근로기준법_원문',
        category=1,
        keywords=('근로기준법',),
        decrees=('시행령', '시행규칙'),
    )
    folder = f'kr/{entry.folder}'
    monkeypatch.setattr(law_scope, 'load_law_scope', lambda: (entry,))
    repo = tmp_path / 'legalize'
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    head = "---\n제목: {t}\n공포일자: {d}\n공포번호: '1'\n시행일자: {d}\n상태: 시행\n---\n"
    commit(
        repo,
        {f'{folder}/법률.md': head.format(t='근로기준법', d='1997-03-13')},
        '1997-03-13',
        '법률: 근로기준법 (폐지)',
    )
    commit(
        repo,
        {
            f'{folder}/법률(법률).md': head.format(t='근로기준법', d='2007-04-11'),
            f'{folder}/시행령.md': head.format(t='근로기준법 시행령', d='2007-06-29'),
            f'{folder}/시행규칙.md': head.format(t='근로기준법 시행규칙', d='2007-07-24'),
        },
        '2007-07-24',
        '법률: 근로기준법 (전부개정)',
    )
    documents = [('근로기준법', kind, None) for kind in b.KINDS]
    paths = b.find_files(b.Repo(repo), '2026-10-20', documents)
    assert paths == {
        '근로기준법': f'{folder}/법률(법률).md',
        '근로기준법 시행령': f'{folder}/시행령.md',
        '근로기준법 시행규칙': f'{folder}/시행규칙.md',
    }


# ── Article references, links and CSV ──────────────────────────────────


def test_refs_skip_articles_of_another_laws_addendum():
    """'법률 제7379호 근로자퇴직급여보장법 부칙 제2조제1항' is not Article 2 of this act (Wage Claim Guarantee Act Article 10)."""
    text = '제9조에 따른 부담금. 3. 법률 제7379호 근로자퇴직급여보장법 부칙 제2조제1항에 따른 퇴직보험'
    own = '임금채권보장법'
    assert [(d, n) for d, n, _ in b.refs(text, own, {}, b.doc_names()) if d == own] == [(own, '제9조')]


def row(law, kind, no, text, deleted=0):
    doc = b.doc_name(law, kind)
    return {'law': doc, 'article_id': f'{doc} {no}', 'kind': kind, 'parent_law': law, 'text': text, 'deleted': deleted}


def test_link_uses_one_rule_for_every_document():
    """Same document -> related, parent document -> parent, the reverse -> child. Deleted articles are never linked (laws and decrees alike)."""
    law = '근로기준법'
    rows = [
        row(law, '법률', '제1조', '제2조와 제3조에 따른다.'),
        row(law, '법률', '제2조', '삭제 <2019.1.15>', deleted=1),
        row(law, '법률', '제3조', '본문'),
        row(law, '시행령', '제1조', '법 제1조 및 제3조에 따라 제2조를 정한다.'),
        row(law, '시행령', '제2조', '법 제2조에 따른다.'),
        row(law, '시행규칙', '제1조', '영 제1조와 법 제3조에 따른다.'),
    ]
    stats = b.link(rows)
    got = {r['article_id']: (r['related_ids'], r['parent_ids'], r['child_ids']) for r in rows}
    assert got == {
        '근로기준법 제1조': ('근로기준법 제3조', None, '근로기준법 시행령 제1조'),
        '근로기준법 제2조': (None, None, None),
        '근로기준법 제3조': (None, None, '근로기준법 시행령 제1조|근로기준법 시행규칙 제1조'),
        '근로기준법 시행령 제1조': (
            '근로기준법 시행령 제2조',
            '근로기준법 제1조|근로기준법 제3조',
            '근로기준법 시행규칙 제1조',
        ),
        '근로기준법 시행령 제2조': (None, None, None),
        '근로기준법 시행규칙 제1조': (None, '근로기준법 시행령 제1조|근로기준법 제3조', None),
    }
    assert stats['dangling'] == []


def test_csv_bytes_bom_and_lf():
    import pandas as pd

    data = b.to_csv_bytes(pd.DataFrame({'a': ['줄1\n줄2', None], 'b': [1, 0]}))
    assert data.startswith('\ufeff'.encode()) and b'\r' not in data
    assert data.decode('utf-8-sig') == 'a,b\n"줄1\n줄2",1\n,0\n'


def test_check_reports_first_difference():
    line, mine, theirs = b.first_diff(b'a\nb\nc', b'a\nx\nc')
    assert (line, mine, theirs) == (2, 'b', 'x')


# ── Acceptance: byte comparison with the repo CSVs using a real legalize-kr ──


@pytest.mark.network
def test_generated_csvs_match_repo_except_known_rule_changes():
    """LEGALIZE_KR=<legalize-kr clone> uv run pytest -m network -k known_rule_changes

    data/v4 was generated before the 2026-11-03 rule change. Only the full-revision start (effective_date of
    Article 1 of the Employee Retirement Benefit Security Act) and one supplementary special-case row differ;
    everything else is identical cell by cell.
    """
    import pandas as pd

    src = os.environ.get('LEGALIZE_KR')
    if not src or not (Path(src, '.git').exists() or Path(src, 'HEAD').exists()):  # regular and bare clones
        pytest.skip('LEGALIZE_KR에 legalize-kr 클론 경로를 넣으세요')
    files, _, stats = b.build(src, '2026-10-20')
    assert re.fullmatch(r'[0-9a-f]{40}', stats['head'])
    for name, repo_csv in ((b.LAW_CSV, V4_ARTICLES), (b.DECREE_CSV, V4_DECREE_ARTICLES)):
        new = pd.read_csv(io.BytesIO(files[name]), encoding='utf-8-sig', dtype=str, keep_default_na=False)
        old = pd.read_csv(repo_csv, encoding='utf-8-sig', dtype=str, keep_default_na=False)
        added = new[new['article_no'].str.startswith('부칙<')]
        assert list(added['article_id']) == ['근로자퇴직급여 보장법 부칙<제21475호>제2조']
        new = new.drop(added.index).reset_index(drop=True)
        changed = new != old
        cells = [(new.at[i, 'article_id'], new.columns[j]) for i, j in zip(*changed.to_numpy().nonzero())]
        assert cells == [('근로자퇴직급여 보장법 제1조', 'effective_date')]


def test_row_order_laws_then_decrees_by_name():
    """Laws follow the shared scope order and decrees sort by law name (embedding batches and data/decree_exp candidate numbers depend on this order)."""
    order = b.doc_order()
    included = {row['law'] for row in csv.DictReader(io.StringIO(V4_ARTICLES.read_text(encoding='utf-8-sig')))}
    laws = [entry for entry in law_scope.load_law_scope() if entry.name in included]
    law_count = len(laws)
    assert order[:law_count] == [(entry.name, '법률') for entry in laws]
    assert order[law_count:] == [
        (entry.name, kind) for entry in sorted(laws, key=lambda law: law.name) for kind in entry.decrees
    ]


# ── Supplementary special-case articles ────────────────────────────────

SPECIAL = (
    '부칙 <제100호,2020.1.1>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다.\n\n'
    '제2조(옛 특례) 제3조에도 불구하고 2025년 12월 31일까지는 종전의 규정에 따른다.\n\n'
    '부칙 <제200호,2025.4.2>\n\n제1조(시행일) 이 법은 2026년 1월 1일부터 시행한다.\n\n'
    '제2조(적용례) 제2조의 개정규정은 이 법 시행 이후부터 적용한다.\n\n'
    '제3조(요율에 관한 특례) ① 제2조제3항의 개정규정에도 불구하고 2026년부터 2032년까지는 다음 각 호의 비율로 한다.\n\n'
    '1. 2026년은 1만분의 475\n\n2. 2027년은 1만분의 500\n\n'
    '② 「다른 법」 제9조에도 불구하고 같다.\n\n'
    '제4조(다른 법 특례) 「다른 법」 제3조에도 불구하고 2030년까지는 그러하지 아니하다.\n\n'
    '부칙(정부조직법) <제250호,2025.10.1>\n\n제1조(시행일) 생략\n\n제2조(특례) 제3조에도 불구하고 2030년까지 같다.\n\n'
    '부칙 <제300호,2026.9.1>\n\n제1조(시행일) 이 법은 2027년 1월 1일부터 시행한다.\n\n'
    '제2조(신고 특례) 제3조의 개정규정에도 불구하고 2027년 3월 15일까지 신고하여야 한다.\n'
)
USED = [
    {'공포번호': '100', '시행일자': '2020-01-01'},
    {'공포번호': '200', '시행일자': '2026-01-01'},
    {'공포번호': '250', '시행일자': '2025-10-01'},
    {'공포번호': '300', '시행일자': '2027-01-01'},
]


def test_addendum_overrides_keep_running_special_cases_of_the_main_text():
    """Include a supplementary article that temporarily replaces a main-text article of this document ('제N조…에도 불구하고'), when its deadline is after the reference date and it is in effect.

    Excluded: past deadline (No. 100), replacing only another act's article (No. 200 Article 4), another act's
    supplementary provision (No. 250), and provisions not yet in effect (No. 300).
    """
    m = md(
        '300', '2026-09-01', '2027-01-01', article('제2조', '요율', '본칙') + article('제3조', '신고', '본칙'), SPECIAL
    )
    got = b.addendum_overrides(m, USED, '2026-11-03', {'제2조', '제3조'})
    assert [(r['no'], r['title'], r['eff'], r['targets']) for r in got] == [
        ('부칙<제200호>제3조', '요율에 관한 특례', '2026-01-01', ['제2조'])
    ]
    assert got[0]['text'] == (
        '① 제2조제3항의 개정규정에도 불구하고 2026년부터 2032년까지는 다음 각 호의 비율로 한다.\n'
        '1. 2026년은 1만분의 475\n2. 2027년은 1만분의 500\n② 「다른 법」 제9조에도 불구하고 같다.'
    )
    assert got[0]['chapter'] == '부칙 <제200호,2025.4.2>'
    # the main-text article it replaces is out of scope
    assert b.addendum_overrides(m, USED, '2026-11-03', {'제3조'}) == []
    assert b.addendum_overrides(m, USED, '2033-01-01', {'제2조', '제3조'}) == []  # past its deadline


# ── Scope lists (documents with only some articles) ─────────────────────


def test_load_scope_reads_law_kind_article(tmp_path):
    p = tmp_path / 'scope.csv'
    p.write_text(
        '﻿law,kind,article_no,priority\n소득세법,법률,제1조,1\n소득세법,시행령,제2조,1\n소득세법,법률,제3조,2\n', 'utf-8'
    )
    assert b.load_scope(p) == {('소득세법', '법률'): {'제1조', '제3조'}, ('소득세법', '시행령'): {'제2조'}}


def test_full_laws_use_registry_names_and_exclude_v5_article_selections(monkeypatch):
    scope = b.load_scope(b.TAX_SCOPE)
    first, *others = [law for law, kind in b.doc_order(scope) if kind == '법률']
    renamed_scope = tuple(
        entry.model_copy(update={'name': '시험법'}) if entry.name == first else entry
        for entry in law_scope.load_law_scope()
    )
    monkeypatch.setattr(law_scope, 'load_law_scope', lambda: renamed_scope)

    laws = [law for law, kind in b.doc_order(scope) if kind == '법률']
    assert laws == ['시험법', *others]
    assert not set(laws) & {law for law, _ in scope}


def test_canonical_v5_scope_rejects_a_law_absent_from_manifest(tmp_path, monkeypatch):
    scope = tmp_path / 'scope.csv'
    scope.write_text('law,kind,article_no\n시험법,법률,제1조\n', encoding='utf-8')
    monkeypatch.setattr(b, 'TAX_SCOPE', scope)

    with pytest.raises(ValueError, match='조문 범위 목록의 법령이 공통 범위에 없습니다: 시험법'):
        b.load_scope(scope)


def test_alternate_scope_selects_partial_laws_and_restores_omitted_full_laws(tmp_path):
    alternate = tmp_path / 'alternate.csv'
    alternate.write_text('law,kind,article_no\n근로기준법,법률,제1조\n국민연금법,법률,제2조\n', encoding='utf-8')

    documents = b.docs(b.load_scope(alternate))

    assert [doc for doc in documents if doc[0] == '근로기준법'] == [('근로기준법', '법률', {'제1조'})]
    assert [doc for doc in documents if doc[0] == '소득세법'] == [('소득세법', kind, None) for kind in b.KINDS]
    assert len({(law, kind) for law, kind, _ in documents}) == len(documents)


def test_build_full_law_with_no_subordinate_documents(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, [('2020-01-01', '100', '2020-01-01', V1, '')])
    entry = law_scope.LawScope(name='시험법', folder='시험법', category=1, keywords=('시험법',), decrees=())
    monkeypatch.setattr(law_scope, 'load_law_scope', lambda: (entry,))

    _, _, stats = b.build(repo.path, '2026-10-20', scope={})

    assert stats['paths'] == {'시험법': PATH}
    assert stats['law_rows'] == stats['decree_rows'] == 3
    with pytest.raises(ValueError, match='시험법 시행규칙'):
        b.build(repo.path, '2026-10-20', scope={('시험법', '시행규칙'): {'제1조'}})


@pytest.fixture
def law_with_decree(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, [('2020-01-01', '100', '2020-01-01', V1, '')])
    entry = law_scope.LawScope(name='시험법', folder='시험법', category=1, keywords=('시험법',), decrees=('시행령',))
    monkeypatch.setattr(law_scope, 'load_law_scope', lambda: (entry,))
    monkeypatch.setattr(b, 'v4_laws', lambda: ('시험법',))
    decree = 'kr/시험법/시행령.md'
    first = md('101', '2021-01-01', '2021-01-01', article('제1조', '목적', '시행령 본문'))
    first = first.replace('시험법', '시험법 시행령')
    commit(repo.path, {decree: first}, '2021-01-01', '대통령령: 시험법 시행령 (제정)')
    return repo, decree


@pytest.mark.parametrize('damage', ['title-changed', 'path-deleted', 'duplicate-title'])
def test_build_rejects_missing_or_ambiguous_required_subordinate_document(law_with_decree, damage):
    repo, decree = law_with_decree
    _, _, before = b.build(repo.path, '2022-01-01')
    assert before['paths'] == {'시험법': PATH, '시험법 시행령': decree}

    changes = {}
    if damage == 'title-changed':
        body = article('제1조', '목적', '시행령 본문')
        changes[decree] = md('102', '2023-01-01', '2023-01-01', body).replace('시험법', '다른 법 시행령')
    elif damage == 'duplicate-title':
        changes['kr/시험법/시행령(대통령령).md'] = (repo.path / decree).read_text(encoding='utf-8')
    else:
        (repo.path / decree).unlink()
    commit(repo.path, changes, '2023-01-01', '대통령령: 시험법 시행령 (일부개정)')

    with pytest.raises(ValueError, match='시험법 시행령'):
        b.build(repo.path, '2026-10-20')


@pytest.mark.parametrize(
    ('expanded', 'decrees', 'selected_no'),
    [
        ('소득세법', ('시행령', '시행규칙'), '제1조'),
        ('농어촌특별세법', ('시행령',), '제2조'),
    ],
)
def test_full_corpus_matches_the_union_and_preserves_other_rows(tmp_path, monkeypatch, expanded, decrees, selected_no):
    """Exercise the checked-in scope on a small source with the declared subordinate documents."""
    other_tax, labor = '지방세법', '시험법'
    kinds = ('법률', *decrees)
    legacy = {(expanded, kind): {selected_no} for kind in kinds}
    legacy[(other_tax, '법률')] = {'제85조'}
    configured = b.load_scope(b.TAX_SCOPE)
    current = {key: numbers & configured[key] for key, numbers in legacy.items() if key in configured}
    entries = tuple(
        law_scope.LawScope(
            name=law, folder=law, category=1, keywords=(law,), decrees=decrees if law == expanded else ()
        )
        for law in (labor, expanded, other_tax)
    )
    monkeypatch.setattr(law_scope, 'load_law_scope', lambda: entries)
    source = tmp_path / 'source'
    subprocess.run(['git', 'init', '-q', str(source)], check=True)
    date = '2020-01-01'
    body = article(selected_no, '목적', '선택 조문') + article('제800조', '전체', f'{selected_no}에 따른 본문')
    body += article('제801조', '', '삭제 <2019.1.1>')
    files = {
        f'kr/{expanded}/{kind}.md': md('100', date, date, body).replace('시험법', b.doc_name(expanded, kind))
        for kind in kinds
    }
    files[f'kr/{other_tax}/법률.md'] = md(
        '100', date, date, article('제85조', '목적', '선택 조문') + article('제86조', '다른 조문', '범위 밖')
    ).replace('시험법', other_tax)
    files[f'kr/{labor}/법률.md'] = md('100', date, date, body)
    commit(source, files, date, '합성 법령 (제정)')

    def build_rows(scope):
        output, _, _ = b.build(source, date, scope=scope, version='v5')
        combined = output[b.csv_names('v5')[1]].decode('utf-8-sig')
        return list(csv.DictReader(io.StringIO(combined)))

    before, after = build_rows(legacy), build_rows(current)
    selected = {row['article_id'] for row in before if row['parent_law'] == expanded}
    remaining = {f'{b.doc_name(expanded, kind)} 제800조' for kind in kinds}
    assert {row['article_id'] for row in after if row['parent_law'] == expanded and row['deleted'] == '0'} == (
        selected | remaining
    )
    assert {row['article_id'] for row in after if row['parent_law'] == expanded and row['deleted'] == '1'} == {
        f'{b.doc_name(expanded, kind)} 제801조' for kind in kinds
    }
    assert [row for row in after if row['parent_law'] != expanded] == [
        row for row in before if row['parent_law'] != expanded
    ]


def test_v4_full_laws_do_not_follow_the_v5_selection(tmp_path, monkeypatch):
    scope = tmp_path / 'scope.csv'
    scope.write_text('law,kind,article_no\n지방세법,법률,제85조\n', encoding='utf-8')
    monkeypatch.setattr(b, 'TAX_SCOPE', scope)

    with V4_ARTICLES.open(encoding='utf-8-sig', newline='') as baseline:
        expected = {row['law'] for row in csv.DictReader(baseline)}
    assert {law for law, kind in b.doc_order() if kind == '법률'} == expected


def test_docs_put_scoped_documents_after_the_full_ones():
    """Append scope-list documents after whole documents, laws first and then decrees by name."""
    scope = {('소득세법', '시행령'): {'제2조'}, ('국민연금법', '법률'): {'제1조'}, ('소득세법', '법률'): {'제1조'}}
    docs = b.docs(scope)
    order = b.doc_order(scope)
    doc_count = len(order)
    assert docs[:doc_count] == [(law, kind, None) for law, kind in order]
    assert docs[doc_count:] == [  # laws follow the order in which they first appear in the list
        ('소득세법', '법률', {'제1조'}),
        ('국민연금법', '법률', {'제1조'}),
        ('소득세법', '시행령', {'제2조'}),
    ]
    assert b.docs(None) == [(law, kind, None) for law, kind in b.doc_order()]


def test_build_rows_keeps_only_scoped_articles_and_their_addendum_overrides(tmp_path):
    special = (
        '부칙 <제200호,2026.4.7>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다.\n\n'
        '제2조(벌칙 특례) 제3조에도 불구하고 2030년 12월 31일까지는 종전의 규정에 따른다.\n\n'
        '제3조(정의 특례) 제2조에도 불구하고 2030년까지 같다.\n\n'
    )
    v2 = V1.replace('처음 벌칙', '바뀐 벌칙')
    repo = make_repo(
        tmp_path, [('2020-01-01', '100', '2020-01-01', V1, ''), ('2026-04-07', '200', '2026-04-07', v2, special)]
    )
    rows, _ = b.build_rows(repo, {'시험법': PATH}, '2026-10-20', [('시험법', '법률', {'제1조', '제3조'})])
    assert [(r['article_id'], r['chapter'], r['effective_date']) for r in rows] == [
        ('시험법 제1조', None, '2020-01-01'),
        ('시험법 제3조', None, '2026-04-07'),
        ('시험법 부칙<제200호>제2조', '부칙 <제200호,2026.4.7>', '2026-04-07'),
    ]
    assert rows[-1]['title'] == '벌칙 특례' and rows[-1]['deleted'] == 0
    with pytest.raises(ValueError, match='범위 목록의 조문이 없습니다'):
        b.build_rows(repo, {'시험법': PATH}, '2026-10-20', [('시험법', '법률', {'제1조', '제9조'})])
    # whole documents (scope None) follow the same rule: every main-text article is a target (enabled for labor documents too on 2026-11-03)
    full, _ = b.build_rows(repo, {'시험법': PATH}, '2026-10-20', [('시험법', '법률', None)])
    assert [r['article_id'] for r in full] == [
        '시험법 제1조',
        '시험법 제2조',
        '시험법 제3조',
        '시험법 부칙<제200호>제2조',
        '시험법 부칙<제200호>제3조',
    ]


@pytest.mark.parametrize(('owner', 'deleted'), [('', 1), ('(다른법)', 0)])
def test_build_rows_applies_expiry_only_to_the_law_that_owns_the_addendum(tmp_path, owner, deleted):
    addendum = (
        f'부칙{owner} <제300호,2020.1.1>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다.\n\n'
        '제2조(유효기간) 제1조의 개정규정은 2020년 12월 31일까지 효력을 가진다.'
    )
    repo = make_repo(tmp_path, [('2020-01-01', '300', '2020-01-01', V1, addendum)])
    rows, _ = b.build_rows(repo, {'시험법': PATH}, '2026-10-20', [('시험법', '법률', {'제1조'})])
    assert [(row['article_no'], row['deleted']) for row in rows] == [('제1조', deleted)]


def test_csv_names_follow_the_dataset_version():
    assert b.csv_names('v4') == (b.LAW_CSV, b.DECREE_CSV) == ('articles_v4.csv', 'law_articles_v4_decree.csv')
    assert b.csv_names('v5') == ('articles_v5.csv', 'law_articles_v5_decree.csv')
