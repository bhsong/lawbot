"""Tests for collecting Ministry of Economy and Finance boards."""

from datetime import timedelta

from source_hub import cli, mofe
from source_hub.config import load
from source_hub.store import Registry
from test_moel_rss import NOW, setting

SOURCE = 'mofe-laws'
HOST = 'https://mofe.go.kr'
BOARD = HOST + '/com/bbs/ComtnbbsList.do?bbsId=MOSFBBS_000000000059&menuNo=7080200'
ARTICLE = (
    HOST
    + '/com/bbs/detailComtnbbsView.do?searchBbsId1=MOSFBBS_000000000059&menuNo=7080200&searchNttId1=MOSF_000000000000001'
)


def test_official_board_collects_metadata_and_preserves_last_success(tmp_path, monkeypatch):
    registry = Registry(load(), tmp_path / 'registry.db')
    database = tmp_path / 'materials.db'
    calls = []
    bodies = {
        HOST + '/robots.txt': b'User-agent: *\nDisallow: /sch/',
        BOARD: b"""<ul class="boardType3 explnList"><li><h3>
        <a href="javascript:fn_egov_select('MOSF_000000000000001','MOSFBBS_000000000059');">Corrected</a>
        </h3><span class="date">2026.11.13.</span></li><li><h3>
        <a href="javascript:fn_egov_select('MOSF_000000000000002');">Board only</a>
        </h3><span class="date">2026.11.12.</span></li></ul>""",
    }

    def read(url, media, limit):
        calls.append(url)
        return bodies[url]

    monkeypatch.setattr(mofe, 'read_response', read)
    assert mofe.collect(registry, database, SOURCE, now=NOW) == {'outcome': 'disabled'}
    assert calls == []
    setting(registry, 'source', SOURCE, True)
    result = mofe.collect(registry, database, SOURCE, now=NOW, reconcile=True)
    assert result['baseline_count'] == 2
    assert calls == [HOST + '/robots.txt', BOARD]
    assert cli.main(['--database', str(registry.database), 'documents', SOURCE, '--materials', str(database)]) == 0
    body = mofe.documents(database, SOURCE)
    assert body[0]['canonical_url'] == ARTICLE
    assert body[0]['title'] == 'Corrected'
    assert body[0]['published_on'] == '2026-11-13'
    bodies[BOARD] = b'<html>layout changed</html>'
    result = mofe.collect(registry, database, SOURCE, now=NOW + timedelta(days=1))
    assert result['outcome'] == 'error'
    assert mofe.documents(database, SOURCE) == body


def test_publications_reads_list_date_without_detail_requests(tmp_path, monkeypatch):
    registry = Registry(load(), tmp_path / 'registry.db')
    database = tmp_path / 'materials.db'
    pub_board = HOST + mofe.PUBLICATION_PATH
    calls = []
    bodies = {
        HOST + '/robots.txt': b'User-agent: *\nDisallow: /sch/',
        pub_board: """<ul class="nav"><li><a href="/">메뉴</a><li>하위</ul>
        <ul class="boardType3 mt30">
        <li><h3><a href="javascript:fn_egov_select('MOSF_000000000079794');">2025 간추린 개정세법</a></h3>
        <div class="boardInfo"><span class="date">2026.10.30.</span></div></li>
        <li><h3><a href="javascript:fn_egov_select('MOSF_000000000079999');">기타 발간물</a></h3>
        <div class="boardInfo"><span class="date">2026.10.01.</span></div></li>
        </ul>""".encode(),
    }

    def read(url, media, limit):
        calls.append(url)
        return bodies[url]

    monkeypatch.setattr(mofe, 'read_response', read)
    setting(registry, 'source', 'mofe-publications', True)
    result = mofe.collect(registry, database, 'mofe-publications', now=NOW)
    assert result['outcome'] == 'ok'
    assert calls == [HOST + '/robots.txt', pub_board]
    [doc] = mofe.documents(database, 'mofe-publications')
    assert doc['title'] == '2025 간추린 개정세법'
    assert doc['published_on'] == '2026-10-30'


def test_tax_reform_fills_detail_date_once_and_caches(tmp_path, monkeypatch):
    registry = Registry(load(), tmp_path / 'registry.db')
    database = tmp_path / 'materials.db'
    ch = mofe.CHANNELS['mofe-tax-reform']
    board_url = HOST + ch.board_path
    d1 = ch.link('MOSF_000000000080118')
    d2 = ch.link('MOSF_000000000080169')
    calls = []
    bodies = {
        HOST + '/robots.txt': b'User-agent: *\nDisallow: /sch/',
        board_url: """<ul class="boardType3"><li><h3>
        <a href="javascript:fn_egov_select('MOSF_000000000080118');">세법 시행규칙 입법예고</a>
        </h3><span class="date">예고기간 : 2026.12.07. - 2026.12.21.</span></li></ul>""".encode(),
        d1: """<div class="detailBoard"><h3>세법 시행규칙 입법예고</h3>
        <div class="boardInfo"><div class="infoLeft"><span class="date">2026.12.07.</span></div></div>
        <div class="viewCont">PRIVATE BODY TEXT MUST NOT BE STORED</div></div>""".encode(),
        d2: """<div class="detailBoard"><h3>추가 입법예고</h3>
        <div class="boardInfo"><div class="infoLeft"><span class="date">2026.12.11.</span></div></div></div>""".encode(),
    }

    def read(url, media, limit):
        calls.append(url)
        return bodies[url]

    monkeypatch.setattr(mofe, 'read_response', read)
    monkeypatch.setattr(mofe, 'sleep', lambda _: None)
    setting(registry, 'source', 'mofe-tax-reform', True)

    result = mofe.collect(registry, database, 'mofe-tax-reform', now=NOW)
    assert result['outcome'] == 'ok'
    assert calls == [HOST + '/robots.txt', board_url, d1]
    [doc] = mofe.documents(database, 'mofe-tax-reform')
    assert doc['published_on'] == '2026-12-07'
    assert 'PRIVATE BODY TEXT' not in repr(doc)

    # Second run reuses cached published_on and fetches only the newly listed post.
    calls.clear()
    bodies[board_url] = """<ul class="boardType3"><li><h3>
    <a href="javascript:fn_egov_select('MOSF_000000000080118');">세법 시행규칙 입법예고</a>
    </h3><span class="date">예고기간 : 2026.12.07. - 2026.12.21.</span></li><li><h3>
    <a href="javascript:fn_egov_select('MOSF_000000000080169');">추가 입법예고</a>
    </h3><span class="date">예고기간 : 2026.12.11. - 2026.12.29.</span></li></ul>""".encode()
    result = mofe.collect(registry, database, 'mofe-tax-reform', now=NOW + timedelta(days=1))
    assert result['outcome'] == 'ok'
    assert result['new_count'] == 1
    assert calls == [HOST + '/robots.txt', board_url, d2]
    docs = {row['upstream_id']: row['published_on'] for row in mofe.documents(database, 'mofe-tax-reform')}
    assert docs == {'MOSF_000000000080118': '2026-12-07', 'MOSF_000000000080169': '2026-12-11'}


def test_tax_reform_detail_failure_and_robots_disallow_keep_none(tmp_path, monkeypatch):
    registry = Registry(load(), tmp_path / 'registry.db')
    database = tmp_path / 'materials.db'
    ch = mofe.CHANNELS['mofe-tax-reform']
    board_url = HOST + ch.board_path
    d1 = ch.link('MOSF_000000000080118')
    calls = []
    bodies = {
        HOST + '/robots.txt': b'User-agent: *\nDisallow: /lw/lap/detailTbPrvntcView.do',
        board_url: """<ul class="boardType3"><li><h3>
        <a href="javascript:fn_egov_select('MOSF_000000000080118');">입법예고</a>
        </h3><span class="date">예고기간 : 2026.12.07. - 2026.12.21.</span></li></ul>""".encode(),
    }

    def read(url, media, limit):
        calls.append(url)
        if url == d1:
            raise mofe.FetchError('http_503')
        return bodies[url]

    monkeypatch.setattr(mofe, 'read_response', read)
    monkeypatch.setattr(mofe, 'sleep', lambda _: None)
    setting(registry, 'source', 'mofe-tax-reform', True)

    # Disallowed detail path must not be fetched.
    assert mofe.collect(registry, database, 'mofe-tax-reform', now=NOW)['outcome'] == 'ok'
    assert calls == [HOST + '/robots.txt', board_url]
    assert mofe.documents(database, 'mofe-tax-reform')[0]['published_on'] is None

    # Allowed detail path that fails HTTP fetch falls back cleanly to None.
    calls.clear()
    bodies[HOST + '/robots.txt'] = b'User-agent: *\nDisallow: /sch/'
    assert mofe.collect(registry, database, 'mofe-tax-reform', now=NOW + timedelta(days=1))['outcome'] == 'ok'
    assert calls == [HOST + '/robots.txt', board_url, d1]
    assert mofe.documents(database, 'mofe-tax-reform')[0]['published_on'] is None
