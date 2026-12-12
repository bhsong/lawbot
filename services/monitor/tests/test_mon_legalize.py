"""legalize_git collector: reproduces law (legalize-kr) and administrative rule (admrule-kr) changes in temporary git repositories."""

import json
import logging
import sqlite3
from dataclasses import replace

import pytest

from law_calendar.db import migrate
from law_calendar.sync import synchronize
from law_monitor.config import load
from mon_helpers import (
    LAW_PATH,
    WAGE_PATH,
    SourceRepo,
    admrule_md,
    attachment,
    git,
    law_md,
    make_config,
    make_monitor,
)

LABOR_V1 = {'제1조 (목적)': '이 법은 근로조건의 기준을 정한다.', '제54조 (휴게)': '휴게시간을 준다.'}
LABOR_V2 = {'제1조 (목적)': '이 법은 근로조건의 기준을 정한다.', '제54조 (휴게)': '휴게시간을 30분 이상 준다.'}


@pytest.fixture
def legalize(tmp_path):
    repo = SourceRepo(tmp_path / 'src-legalize')
    repo.commit(
        {
            LAW_PATH: law_md('근로기준법', LABOR_V1),
            WAGE_PATH: law_md('최저임금법', {'제1조 (목적)': '최저임금'}),
            'kr/민법/법률.md': law_md('민법', {'제1조 (법원)': '민사'}),
        },
        '법률: 초기',
    )
    return repo


@pytest.fixture
def admrule(tmp_path):
    repo = SourceRepo(tmp_path / 'src-admrule')
    repo.commit(
        {
            '고용노동부/_본부/고시/2026년 적용 최저임금 고시/본문.md': admrule_md(
                '100', '2026년 적용 최저임금 고시', '고용노동부', '시간급 10,320원'
            ),
            '재정경제부/국세청/고시/원천징수 사무처리 고시/본문.md': admrule_md(
                '200', '원천징수 사무처리 고시', '국세청', '원천징수 절차'
            ),
            '재정경제부/국세청/고시/2025년 귀속 경비율 고시/본문.md': admrule_md(
                '300', '2025년 귀속 경비율 고시', '국세청', '경비율'
            ),
        },
        '현행 스냅샷: 초기',
    )
    return repo


def _law_events(summary):
    return [e for e in summary.events if e['source'] == 'legalize_law']


def test_bootstrap_makes_no_events_and_sets_cursor(tmp_path, legalize, admrule):
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    summary = mon.bootstrap()
    assert summary.events == [] and summary.failed == {}
    assert mon.state.cursor('legalize-kr') == legalize.head()
    assert mon.state.cursor('admrule-kr') == admrule.head()
    assert set(mon.state.items('legalize_law')) == {LAW_PATH, WAGE_PATH}  # the Civil Act is not a target
    assert set(mon.state.items('legalize_admrule')) == {'100', '200'}  # the expense-ratio notice has no keyword
    assert list(mon.paths.events.glob('**/*.json')) == []
    clone = mon.paths.repos / 'legalize-kr'
    assert git(clone, 'config', 'remote.origin.partialclonefilter') == 'blob:none'  # partial clone (bare)
    assert git(clone, 'rev-parse', '--is-bare-repository') == 'true'


@pytest.mark.parametrize('mode', ['bootstrap', 'force-bootstrap', 'collect', 'rescan'])
@pytest.mark.parametrize(
    'metadata',
    [
        'unsafe: &cycle [*cycle]',
        'unsafe: ' + '[' * 64 + '0' + ']' * 64,
        'unsafe: [' + ', '.join(['0'] * 9998) + ']',
    ],
    ids=['alias', 'depth', 'nodes'],
)
def test_bad_frontmatter_records_file_failure_and_continues(tmp_path, legalize, admrule, mode, metadata):
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    bootstrap = mode in ('bootstrap', 'force-bootstrap')
    before = None
    if mode != 'bootstrap':
        mon.bootstrap()
        before = mon.state.items('legalize_law')[LAW_PATH]
    broken = law_md('근로기준법', LABOR_V2).replace('---\n', f'---\n{metadata}\n', 1)
    files = {
        LAW_PATH: broken,
        WAGE_PATH: law_md('최저임금법', {'제1조 (목적)': '정상 개정'}),
    }
    if mode == 'rescan':
        legalize.rewrite_history()
    legalize.commit(files, '안전하지 않은 머리말과 정상 법령')
    if mode != 'bootstrap':
        admrule.commit(
            {
                '고용노동부/_본부/고시/2026년 적용 최저임금 고시/본문.md': admrule_md(
                    '100', '2026년 적용 최저임금 고시', '고용노동부', '정상 고시 개정'
                ),
            },
            '정상 고시',
        )
    summary = mon.bootstrap(force=mode == 'force-bootstrap') if bootstrap else mon.collect()
    assert list(summary.failed) == ['legalize_law']
    assert LAW_PATH in summary.failed['legalize_law']
    assert 'legalize_admrule' in summary.ok
    row = mon.state.last_run()
    assert row['status'] == 'partial'
    failure = json.loads(row['summary_json'])['collectors']['legalize_law']['file_failures']
    assert list(failure) == [LAW_PATH]
    assert 'frontmatter' in failure[LAW_PATH].lower()
    assert mon.state.cursor('legalize-kr') == legalize.head()
    items = mon.state.items('legalize_law')
    assert WAGE_PATH in items
    if before is None:
        assert LAW_PATH not in items
        assert summary.events == []
    else:
        assert items[LAW_PATH] == before
    if bootstrap:
        assert summary.events == []
    else:
        assert [ev['target']['item_id'] for ev in _law_events(summary)] == [WAGE_PATH]
        assert any(ev['source'] == 'legalize_admrule' for ev in summary.events)
    assert mon.state.cursor('admrule-kr') == admrule.head()
    retry = mon.collect()
    assert list(retry.failed) == ['legalize_law']
    assert mon.state.cursor('legalize-kr') == legalize.head()
    assert retry.events == []
    assert mon.state.items('legalize_law') == items
    if bootstrap:
        legalize.commit({LAW_PATH: law_md('근로기준법', LABOR_V2)}, '머리말 복구')
        recovered = mon.collect(only='legalize_law')
        assert recovered.failed == {}
        assert set(mon.state.items('legalize_law')) == {LAW_PATH, WAGE_PATH}
        assert mon.state.cursor('legalize-kr') == legalize.head()


@pytest.mark.parametrize('source', ['legalize_law', 'legalize_admrule'])
@pytest.mark.parametrize('repair_before_collect', [False, True])
def test_frontmatter_failure_catches_up_from_last_good_item(tmp_path, legalize, admrule, source, repair_before_collect):
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()
    if source == 'legalize_law':
        repo, repo_key, path, key = legalize, 'legalize-kr', LAW_PATH, LAW_PATH
        repaired = law_md('근로기준법', LABOR_V2)
    else:
        repo, repo_key = admrule, 'admrule-kr'
        path, key = '고용노동부/_본부/고시/2026년 적용 최저임금 고시/본문.md', '100'
        repaired = admrule_md('100', '2026년 적용 최저임금 고시', '고용노동부', '시간급 변경')
    before = mon.state.items(source)[key]
    if source == 'legalize_law':
        other_path = WAGE_PATH
        other_key = WAGE_PATH
        other_text = law_md('최저임금법', {'제1조': '정상 개정'})
    else:
        other_path = '재정경제부/국세청/고시/원천징수 사무처리 고시/본문.md'
        other_key = '200'
        other_text = admrule_md('200', '원천징수 사무처리 고시', '국세청', '정상 개정')
    repo.commit(
        {path: repaired.replace('---\n', '---\nunsafe: &cycle [*cycle]\n', 1), other_path: other_text},
        'broken header and healthy amendment',
    )
    if repair_before_collect:
        repo.commit({path: repaired}, 'repaired header')
    first = mon.collect(only=source)
    assert path in first.failed[source]
    assert mon.state.cursor(repo_key) == repo.head()
    assert mon.state.items(source)[key] == before
    assert [event['target']['item_id'] for event in first.events] == [other_key]
    if not repair_before_collect:
        retry = mon.collect(only=source)
        assert path in retry.failed[source]
        assert retry.events == []
        assert mon.state.items(source)[key] == before
        assert mon.state.cursor(repo_key) == repo.head()
        repo.commit({path: repaired}, 'repaired header')
    recovered = mon.collect(only=source)
    assert recovered.failed == {}
    [event] = recovered.events
    assert event['target']['item_id'] == key
    assert event['change_type'].endswith('_amended')
    assert event['old']['version_key'] == before.version_key
    assert (mon.paths.home / event['new']['file']).read_text(encoding='utf-8') == repaired
    assert mon.state.items(source)[key].version_key == event['new']['version_key']
    again = mon.collect(only=source)
    assert again.failed == {} and again.events == []


@pytest.mark.parametrize('bad_snapshot', [False, True], ids=['new-blob', 'old-snapshot'])
def test_frontmatter_partial_failure_without_other_collectors(tmp_path, legalize, bad_snapshot):
    mon = make_monitor(tmp_path, make_config(legalize))
    mon.bootstrap(only='legalize_law')
    before = mon.state.items('legalize_law')[LAW_PATH]
    broken = '---\nunsafe: &cycle [*cycle]\n---\nbody'
    law = law_md('근로기준법', LABOR_V2)
    if bad_snapshot:
        (mon.paths.files / f'{before.version_key}.md').write_text(broken, encoding='utf-8')
        legalize.rewrite_history()
    else:
        law = broken
    legalize.commit(
        {LAW_PATH: law, WAGE_PATH: law_md('최저임금법', {'제1조 (목적)': '정상 개정'})},
        '일부 머리말 실패',
    )
    summary = mon.collect(only='legalize_law')
    assert summary.ok == [] and list(summary.failed) == ['legalize_law']
    assert [ev['target']['item_id'] for ev in summary.events] == [WAGE_PATH]
    assert mon.state.last_run()['status'] == 'partial'
    assert mon.state.items('legalize_law')[LAW_PATH] == before


def test_replay_frontmatter_failure_preserves_healthy_output(tmp_path, legalize):
    since = legalize.head()
    legalize.commit(
        {
            LAW_PATH: '---\nunsafe: &cycle [*cycle]\n---\nbody',
            WAGE_PATH: law_md('최저임금법', {'제1조 (목적)': '정상 개정'}),
        },
        '일부 머리말 실패',
    )
    mon = make_monitor(tmp_path, make_config(legalize))
    with pytest.raises(ValueError, match=LAW_PATH):
        mon.replay('legalize-kr', since, legalize.head())
    saved = list(mon.paths.replay.glob('**/*.json'))
    assert len(saved) == 1
    assert json.loads(saved[0].read_text(encoding='utf-8'))['target']['item_id'] == WAGE_PATH
    assert mon.state.cursor('legalize-kr') is None
    assert mon.state.items('legalize_law') == {}


@pytest.mark.parametrize('force_bootstrap', [False, True], ids=['keep-cursor', 'force-bootstrap'])
def test_expanded_legalize_scope_does_not_import_history(tmp_path, legalize, admrule, force_bootstrap):
    added_laws = (
        '기간제 및 단시간근로자 보호 등에 관한 법률',
        '남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률',
        '임금채권보장법',
        '파견근로자 보호 등에 관한 법률',
        '농어촌특별세법',
    )
    folders = {name.replace(' ', ''): name for name in added_laws}
    historical = {f'kr/{folder}/법률.md': law_md(name, {'제1조': '기존 조문'}) for folder, name in folders.items()}
    old_config = make_config(legalize, admrule)
    old_monitor = make_monitor(tmp_path, old_config)
    assert old_monitor.bootstrap().failed == {}
    baseline = legalize.commit(historical, 'newly scoped laws were already present')
    assert old_monitor.collect().events == []
    assert old_monitor.state.cursor('legalize-kr') == baseline
    admrule_before = old_monitor.state.items('legalize_admrule')

    expanded_laws = tuple(law for law in load().laws if law.name in folders)
    assert {law.name for law in expanded_laws} == folders.keys()
    expanded = make_monitor(tmp_path, replace(old_config, laws=old_config.laws + expanded_laws))
    if force_bootstrap:
        result = expanded.bootstrap(only='legalize_law', force=True)
        assert result.ok == ['legalize_law'] and result.events == []
        assert set(expanded.state.items('legalize_law')) == {LAW_PATH, WAGE_PATH, *historical}
    assert expanded.state.cursor('legalize-kr') == baseline
    assert expanded.state.items('legalize_admrule') == admrule_before
    assert expanded.collect().events == []

    database = tmp_path / 'calendar.db'
    migrate(database)
    assert synchronize(database, expanded.paths.home) == {'imported': 0, 'unchanged': 0, 'failed': 0, 'skipped': 0}

    path = 'kr/임금채권보장법/법률.md'
    legalize.commit({path: law_md('임금채권보장법', {'제1조': '개정 조문'})}, 'change after scope cutover')
    result = expanded.collect()
    assert result.failed == {}
    [amended] = result.events
    assert amended['change_type'] == 'law_amended' and amended['target']['item_id'] == path
    assert synchronize(database, expanded.paths.home) == {'imported': 1, 'unchanged': 0, 'failed': 0, 'skipped': 0}
    with sqlite3.connect(database) as conn:
        assert conn.execute('SELECT COUNT(*) FROM change_events').fetchone() == (1,)


def test_amendment_makes_one_event_then_zero(tmp_path, legalize, admrule):
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()
    sha = legalize.commit(
        {
            LAW_PATH: law_md(
                '근로기준법',
                LABOR_V2,
                promulgated='2026-06-09',
                effective='2026-12-10',
                addenda=[
                    '부칙 <제1호,2000.1.1>\n\n제1조 (시행일) 이 법은 공포한 날부터 시행한다.',
                    '부칙 <제21784호,2026.6.9>\n\n제1조 (시행일) 이 법은 2026년 12월 10일부터 시행한다.',
                ],
            )
        },
        '법률: 근로기준법 (일부개정)',
        date='2026-06-09T12:00:00+09:00',
    )
    summary = mon.collect()
    events = _law_events(summary)
    assert len(events) == 1
    ev = events[0]
    assert ev['change_type'] == 'law_amended' and ev['category'] == 1
    assert ev['target'] == {'law_name': '근로기준법', 'item_id': LAW_PATH, 'law_id': '000001', 'status': '시행'}
    assert ev['dates'] == {'promulgation': '2026-06-09', 'effective': '2026-12-10'}
    assert ev['context']['commit']['sha'] == sha and ev['context']['commit']['subject'] == '법률: 근로기준법 (일부개정)'
    assert ev['context']['addenda_added'] == [
        '부칙 <제21784호,2026.6.9>\n\n제1조 (시행일) 이 법은 2026년 12월 10일부터 시행한다.'
    ]
    assert ev['context']['amendment_reason'] is None  # filled from the Ministry of Government Legislation API
    assert ev['meta_changes']['시행일자'] == {'old': '2026-01-01', 'new': '2026-12-10'}
    assert [c['article'] for c in ev['diff']['chunks']] == ['제54조', '부칙 <제21784호,2026.6.9>']

    home = mon.paths.home
    diff_text = (home / ev['diff']['path']).read_text(encoding='utf-8')
    assert '+휴게시간을 30분 이상 준다.' in diff_text and '공포일자' not in diff_text  # diff of the body only
    assert (home / ev['old']['file']).read_text(encoding='utf-8') == law_md('근로기준법', LABOR_V1)
    assert (home / ev['new']['file']).exists()
    saved = json.loads((mon.paths.events / '2026-11-02' / f'{ev["event_id"]}.json').read_text(encoding='utf-8'))
    assert saved == ev
    assert mon.state.event_exists(ev['event_id'])

    again = mon.collect()
    assert again.events == []
    assert mon.state.cursor('legalize-kr') == sha


def test_non_target_and_backdated_commits(tmp_path, legalize, admrule):
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()
    legalize.commit({'kr/민법/법률.md': law_md('민법', {'제1조 (법원)': '바뀜'})}, '법률: 민법')
    assert _law_events(mon.collect()) == []

    # legalize-kr commit dates are promulgation dates: a commit that arrived today can be dated before the cursor
    legalize.commit(
        {WAGE_PATH: law_md('최저임금법', {'제1조 (목적)': '최저임금 바뀜'}, promulgated='2019-03-01')},
        '법률: 최저임금법',
        date='2019-03-01T12:00:00+09:00',
    )
    events = _law_events(mon.collect())
    assert [(e['target']['law_name'], e['category'], e['dates']['promulgation']) for e in events] == [
        ('최저임금법', 7, '2019-03-01')
    ]


def test_two_amendments_in_one_range_make_two_events(tmp_path, legalize, admrule):
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()
    legalize.commit({LAW_PATH: law_md('근로기준법', LABOR_V2, promulgated='2026-03-17')}, '개정 1')
    v3 = {**LABOR_V2, '제55조 (휴일)': '유급휴일을 준다.'}
    legalize.commit({LAW_PATH: law_md('근로기준법', v3, promulgated='2026-06-09')}, '개정 2')
    events = _law_events(mon.collect())
    assert [e['dates']['promulgation'] for e in events] == ['2026-03-17', '2026-06-09']
    assert events[0]['new']['version_key'] == events[1]['old']['version_key']
    assert [c['kind'] for c in events[1]['diff']['chunks']] == ['added']


def test_new_and_repealed_law_files(tmp_path, legalize, admrule):
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()
    legalize.commit({'kr/근로기준법/시행령.md': law_md('근로기준법 시행령', {'제1조 (목적)': '시행령'})}, '시행령 제정')
    legalize.commit({WAGE_PATH: law_md('최저임금법', {'제1조 (목적)': '최저임금'}, status='폐지')}, '폐지')
    legalize.commit({LAW_PATH: None}, '파일 삭제')
    events = _law_events(mon.collect())
    assert [(e['target']['item_id'], e['change_type']) for e in events] == [
        ('kr/근로기준법/시행령.md', 'law_new'),
        (WAGE_PATH, 'law_repealed'),
        (LAW_PATH, 'law_repealed'),
    ]
    assert events[0]['old'] is None and events[2]['new'] is None
    assert set(mon.state.items('legalize_law')) == {'kr/근로기준법/시행령.md', WAGE_PATH}


def test_attachment_links_only_vs_new_form(tmp_path, legalize, admrule):
    forms = [attachment('0001', '근로계약서', seq=10)]
    legalize.commit({LAW_PATH: law_md('근로기준법', LABOR_V1, attachments=forms)}, '서식 추가')
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()

    # every amendment changes all attachment links (flSeq): link-only changes are not attachment changes
    relinked = [attachment('0001', '근로계약서', seq=77)]
    legalize.commit({LAW_PATH: law_md('근로기준법', LABOR_V2, attachments=relinked)}, '개정')
    ev = _law_events(mon.collect())[0]
    assert ev['attachments'] == {'added': [], 'removed': [], 'retitled': []}

    more = [attachment('0001', '근로계약서', seq=80), attachment('0002', '취업규칙 신고서', seq=82)]
    legalize.commit({LAW_PATH: law_md('근로기준법', LABOR_V2, attachments=more)}, '서식 신설')
    ev = _law_events(mon.collect())[0]
    assert [a['제목'] for a in ev['attachments']['added']] == ['취업규칙 신고서']
    assert ev['diff']['chunks'] == []  # body unchanged


def test_link_only_change_makes_no_event(tmp_path, legalize, admrule):
    legalize.commit({LAW_PATH: law_md('근로기준법', LABOR_V1, attachments=[attachment('0001', '서식', seq=1)])}, '첨부')
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()
    legalize.commit(
        {LAW_PATH: law_md('근로기준법', LABOR_V1, attachments=[attachment('0001', '서식', seq=9)])}, '링크만'
    )
    assert _law_events(mon.collect()) == []
    assert mon.state.items('legalize_law')[LAW_PATH].version_key != ''  # state updated to the new blob


# ---- Administrative rules ----


def _admrule_events(summary):
    return [e for e in summary.events if e['source'] == 'legalize_admrule']


def test_admrule_keyword_and_agency_filter(tmp_path, legalize, admrule):
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()
    admrule.commit(
        {
            '재정경제부/국세청/고시/원천징수 사무처리 고시/본문.md': admrule_md(
                '200', '원천징수 사무처리 고시', '국세청', '원천징수 절차 개정', number='2026-5'
            ),
            '재정경제부/국세청/고시/2025년 귀속 경비율 고시/본문.md': admrule_md(
                '300', '2025년 귀속 경비율 고시', '국세청', '경비율 개정'
            ),  # no keyword
            '행정안전부/_본부/고시/원천징수 협조 고시/본문.md': admrule_md(
                '400', '원천징수 협조 고시', '행정안전부', '다른 부처'
            ),  # different ministry
            '재정경제부/국세청/고시/지급명세서 제출 고시/본문.md': admrule_md(
                '500', '지급명세서 제출 고시', '국세청', '신설'
            ),
        },
        '고시: 여러 건',
    )
    events = _admrule_events(mon.collect())
    got = sorted((e['target']['item_id'], e['change_type'], e['category']) for e in events)
    assert got == [('200', 'admrule_amended', 3), ('500', 'admrule_new', 3)]
    ev = next(e for e in events if e['target']['item_id'] == '200')
    assert ev['target'] == {'law_name': '원천징수 사무처리 고시', 'item_id': '200', 'agency': '국세청'}
    assert ev['meta_changes']['발령번호'] == {'old': '2026-1', 'new': '2026-5'}


def test_admrule_yearly_name_pattern(tmp_path, legalize, admrule):
    mon = make_monitor(tmp_path, make_config(legalize, admrule, keyword_rules=[]))
    mon.bootstrap()
    admrule.commit(
        {
            '고용노동부/_본부/고시/2027년 적용 최저임금 고시/본문.md': admrule_md(
                '101', '2027년 적용 최저임금 고시', '고용노동부', '시간급 10,800원', issued='2026-08-05'
            )
        },
        '고시: 2027년 적용 최저임금 고시 (2026-50)',
    )
    events = _admrule_events(mon.collect())
    assert [(e['target']['law_name'], e['change_type'], e['category']) for e in events] == [
        ('2027년 적용 최저임금 고시', 'admrule_new', 7)
    ]
    assert events[0]['dates'] == {'promulgation': '2026-08-05', 'effective': '2026-01-01'}


def test_admrule_move_with_same_id_is_not_a_change(tmp_path, legalize, admrule):
    """A renamed ministry changes the path (기획재정부 -> 재정경제부); the same rule ID and content produce no event."""
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()
    admrule.move(
        '재정경제부/국세청/고시/원천징수 사무처리 고시/본문.md',
        '기획재정부/국세청/고시/원천징수 사무처리 고시/본문.md',
        '경로 이동',
    )
    assert _admrule_events(mon.collect()) == []
    assert (
        mon.state.items('legalize_admrule')['200'].file_path == '기획재정부/국세청/고시/원천징수 사무처리 고시/본문.md'
    )


def test_admrule_removed(tmp_path, legalize, admrule):
    mon = make_monitor(tmp_path, make_config(legalize, admrule))
    mon.bootstrap()
    admrule.commit({'재정경제부/국세청/고시/원천징수 사무처리 고시/본문.md': None}, '현행 스냅샷: 제외')
    events = _admrule_events(mon.collect())
    assert [(e['change_type'], e['removed'], e['new']) for e in events] == [('admrule_amended', True, None)]
    assert '200' not in mon.state.items('legalize_admrule')


# ---- Force push ----


def test_force_push_falls_back_to_content_compare(tmp_path, legalize, admrule, caplog):
    config = make_config(legalize, admrule)
    prior = make_config(
        legalize,
        admrule,
        laws=[
            {'name': '근로기준법', 'category': 1},
            {'name': '최저임금법', 'category': 7},
            {'name': '민법', 'category': 1},
        ],
    )
    mon = make_monitor(tmp_path, prior)
    mon.bootstrap()
    legalize.commit({LAW_PATH: law_md('근로기준법', LABOR_V2)}, '개정')
    first = _law_events(mon.collect())
    assert len(first) == 1

    # repository rebuilt: every commit hash changes; meanwhile the Minimum Wage Act changed
    decree = 'kr/최저임금법/시행령.md'
    legalize.commit(
        {
            WAGE_PATH: law_md('최저임금법', {'제1조 (목적)': '최저임금 개정'}),
            decree: law_md('최저임금법 시행령', {'제1조': '시행령 제정'}),
        },
        '개정과 제정',
    )
    legalize.rewrite_history()
    # The previously tracked Civil Act is outside the new scope, not a repeal.
    mon = make_monitor(tmp_path, config)
    with caplog.at_level(logging.WARNING, logger='law_monitor'):
        summary = mon.collect()
    events = _law_events(summary)
    assert {e['target']['item_id']: e['change_type'] for e in events} == {WAGE_PATH: 'law_amended', decree: 'law_new'}
    assert all(e['context']['commit'] is None and e['context']['fallback'] == 'content_compare' for e in events)
    amended = next(e for e in events if e['change_type'] == 'law_amended')
    assert '+최저임금 개정' in (mon.paths.home / amended['diff']['path']).read_text(encoding='utf-8')
    assert any('커서' in r.message for r in caplog.records)
    assert mon.state.cursor('legalize-kr') == legalize.head()
    assert _law_events(mon.collect()) == []
