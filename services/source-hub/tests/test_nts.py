"""Tests for collecting National Tax Service boards and guides."""

from datetime import timedelta

from source_hub import cli, materials, nts
from source_hub.config import load
from source_hub.store import Registry
from test_moel_rss import NOW, setting


def test_nts_dated_list_and_off(tmp_path, monkeypatch):
    registry = Registry(load(), tmp_path / 'registry.db')
    path = tmp_path / 'materials.db'
    calls = []
    html = b"""<div class="bbs_ListA"><table><tbody><tr><td data-table="subject">
      <a class="nttInfoBtn" data-id="123" title="Official notice"><span>N</span></a></td>
      <td data-table="date">2026.11.13.</td></tr></tbody></table></div>"""

    def read(url, media, limit):
        calls.append(url)
        return b'User-agent: *\nAllow: /' if url.endswith('/robots.txt') else html

    monkeypatch.setattr(nts, 'read_response', read)
    assert nts.collect(registry, path, 'nts-notice', now=NOW)['outcome'] == 'disabled'
    assert not calls
    setting(registry, 'source', 'nts-notice', True)
    assert nts.collect(registry, path, 'nts-notice', now=NOW)['baseline_count'] == 1
    [doc] = materials.documents(path, 'nts-notice')
    assert doc['published_on'] == '2026-11-13'
    assert doc['canonical_url'] == nts.HOST + '/nts/na/ntt/selectNttInfo.do?mi=2207&nttSn=123'
    assert len(calls) == 2
    assert nts.collect(registry, path, 'nts-notice', now=NOW + timedelta(days=1))['new_count'] == 0


def test_booklet_metadata_uses_public_guide_link():
    data = """<div class="totalWrap"><a href="/comm/nttFileDownload.do?fileKey=private-token">
      <span>2025년 연말정산 신고안내(책자)</span></a></div>""".encode()
    [doc] = nts.parse_guide(data, 'nts-tax-02')
    assert doc.published_on is None
    assert doc.canonical_url == nts.HOST + nts.GUIDE
    assert 'private-token' not in repr(doc)


def test_hometax_is_listed_without_a_collection_route(tmp_path):
    registry = Registry(load(), tmp_path / 'registry.db')
    sources = [row for row in registry.snapshot()['sources'] if row['agency'] == 'hometax']
    assert sources
    assert all(row['verification'] == 'manual_review' and not row['runnable'] for row in sources)
    assert all(row['source_id'] not in cli.COLLECTORS for row in sources)


def test_nts_undated_board_fills_detail_date_once_and_caches(tmp_path, monkeypatch):
    registry = Registry(load(), tmp_path / 'registry.db')
    path = tmp_path / 'materials.db'
    board_url = nts.HOST + nts.CHANNELS['nts-tax-references']
    detail_url = nts.HOST + '/nts/na/ntt/selectNttInfo.do?mi=2306&nttSn=1339224'
    calls = []
    list_html = """<div class="bbs_ListA"><table><tbody><tr>
      <td data-table="subject"><a class="nttInfoBtn" data-id="1339224" title="연말정산 문답"></a></td>
      <td data-table="write"></td></tr></tbody></table></div>""".encode()
    detail_html = """<div class="bbs_ViewA"><h3>연말정산 문답</h3>
      <ul class="bbsV_data"><li><strong> 작성일자</strong> 2024.12.31.</li>
      <li><strong>조회수</strong>12402</li></ul>
      <div class="bbsV_cont"><p>PRIVATE BODY CONTENT</p></div></div>""".encode()

    def read(url, media, limit):
        calls.append(url)
        if url.endswith('/robots.txt'):
            return b'User-agent: *\nAllow: /'
        if url == board_url:
            return list_html
        if url == detail_url:
            return detail_html
        raise AssertionError(f'Unexpected URL: {url}')

    monkeypatch.setattr(nts, 'read_response', read)
    monkeypatch.setattr(nts, 'sleep', lambda _: None)
    setting(registry, 'source', 'nts-tax-references', True)

    assert nts.collect(registry, path, 'nts-tax-references', now=NOW)['baseline_count'] == 1
    assert calls == [nts.HOST + '/robots.txt', board_url, detail_url]
    [doc] = materials.documents(path, 'nts-tax-references')
    assert doc['published_on'] == '2024-12-31'
    assert 'PRIVATE BODY CONTENT' not in repr(doc)

    # Next run reuses stored published_on without requesting the detail page again.
    calls.clear()
    assert nts.collect(registry, path, 'nts-tax-references', now=NOW + timedelta(days=1))['new_count'] == 0
    assert calls == [nts.HOST + '/robots.txt', board_url]


def test_nts_undated_detail_failure_and_robots_disallow_keep_none(tmp_path, monkeypatch):
    registry = Registry(load(), tmp_path / 'registry.db')
    path = tmp_path / 'materials.db'
    board_url = nts.HOST + nts.CHANNELS['nts-withholding']
    detail_url = nts.HOST + '/nts/na/ntt/selectNttInfo.do?mi=2425&nttSn=1322139'
    calls = []
    robots_body = b'User-agent: *\nDisallow: /nts/na/ntt/selectNttInfo.do'
    list_html = """<div class="bbs_ListA"><table><tbody><tr>
      <td data-table="subject"><a class="nttInfoBtn" data-id="1322139" title="원천세 자료"></a></td>
      <td data-table="write"></td></tr></tbody></table></div>""".encode()

    def read(url, media, limit):
        calls.append(url)
        if url.endswith('/robots.txt'):
            return robots_body
        if url == board_url:
            return list_html
        if url == detail_url:
            raise nts.FetchError('http_503')
        raise AssertionError(f'Unexpected URL: {url}')

    monkeypatch.setattr(nts, 'read_response', read)
    monkeypatch.setattr(nts, 'sleep', lambda _: None)
    setting(registry, 'source', 'nts-withholding', True)

    assert nts.collect(registry, path, 'nts-withholding', now=NOW)['outcome'] == 'ok'
    assert calls == [nts.HOST + '/robots.txt', board_url]
    assert materials.documents(path, 'nts-withholding')[0]['published_on'] is None

    calls.clear()
    robots_body = b'User-agent: *\nAllow: /'
    assert nts.collect(registry, path, 'nts-withholding', now=NOW + timedelta(days=1))['outcome'] == 'ok'
    assert calls == [nts.HOST + '/robots.txt', board_url, detail_url]
    assert materials.documents(path, 'nts-withholding')[0]['published_on'] is None


def test_nts_dated_board_never_fetches_detail_even_when_list_date_missing(tmp_path, monkeypatch):
    registry = Registry(load(), tmp_path / 'registry.db')
    path = tmp_path / 'materials.db'
    board_url = nts.HOST + nts.CHANNELS['nts-notice']
    calls = []
    list_html = """<div class="bbs_ListA"><table><tbody><tr>
      <td data-table="subject"><a class="nttInfoBtn" data-id="999" title="공지"></a></td>
      <td data-table="date"></td></tr></tbody></table></div>""".encode()

    def read(url, media, limit):
        calls.append(url)
        if url.endswith('/robots.txt'):
            return b'User-agent: *\nAllow: /'
        if url == board_url:
            return list_html
        raise AssertionError(f'Detail lookup must not run for nts-notice: {url}')

    monkeypatch.setattr(nts, 'read_response', read)
    setting(registry, 'source', 'nts-notice', True)
    assert nts.collect(registry, path, 'nts-notice', now=NOW)['outcome'] == 'ok'
    assert calls == [nts.HOST + '/robots.txt', board_url]
    assert materials.documents(path, 'nts-notice')[0]['published_on'] is None
