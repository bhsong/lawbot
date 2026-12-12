"""Law data manifest (manifest): hash and article count checks, and refusing web app startup.

Only reads the real article CSVs and manifests in data/ (changes are made on copies in tmp_path).
"""

import json
import shutil

import pytest

import lawbot.service as service
from fakes import FakeLLM, FakeRetriever
from lawbot import check_deploy, manifest
from lawbot.paths import V4_ARTICLES


def copy_v4(tmp_path, edit=None):
    """Copy the v4 article CSV and manifest to tmp_path; ``edit(csv text, manifest dict)`` can change them."""
    csv, m = tmp_path / V4_ARTICLES.name, json.loads(manifest.path_for(V4_ARTICLES).read_text(encoding='utf-8'))
    data = V4_ARTICLES.read_bytes()  # bytes as is (changed BOM or newlines change the hash)
    if edit:
        data = edit(data, m)
    csv.write_bytes(data)
    (tmp_path / manifest.NAME).write_text(json.dumps(m, ensure_ascii=False), encoding='utf-8')
    return csv


def one_char(data, m):
    # change one character of the text (article count unchanged)
    return data.replace('사용자는'.encode(), '사용지는'.encode(), 1)


def levels(out):
    return {level for level, _ in out}


# ---- Repo manifests ----
@pytest.mark.parametrize('articles,version,total', [(V4_ARTICLES, 'v4', 415)])
def test_repo_manifests_match_data(articles, version, total):
    m = manifest.load(articles)
    assert m['dataset_version'] == version and m['articles_total'] == total
    assert levels(manifest.verify(articles, m)) == {'OK'}
    assert manifest.check(articles) == m


def test_v4_manifest_contents():
    m = manifest.load(V4_ARTICLES)
    assert m['collected_date'] == '2026-10-20' and m['source']['name'] == 'Legalize KR'
    assert sum(m['articles_by_law'].values()) == m['articles_by_kind']['법률'] == 415
    assert m['trained_on'] == {'embedding': 'v4', 'fast_lora': 'v4'}


# ---- Mismatches ----
def test_hash_mismatch(tmp_path):
    csv = copy_v4(tmp_path, one_char)
    out = manifest.verify(csv, manifest.load(csv))
    assert [lv for lv, msg in out if 'sha256' in msg] == ['FAIL']
    assert [lv for lv, msg in out if '비삭제 조문' in msg] == ['OK']
    with pytest.raises(RuntimeError, match='매니페스트와 다릅니다'):
        manifest.check(csv)


def test_count_mismatch(tmp_path):
    def fewer(data, m):
        m['articles_total'], m['articles_by_law']['최저임금법'] = 414, 31
        return data

    csv = copy_v4(tmp_path, fewer)
    fails = [msg for lv, msg in manifest.verify(csv, manifest.load(csv)) if lv == 'FAIL']
    assert any('비삭제 조문 415개 (매니페스트 414)' in f for f in fails) and any('법령별' in f for f in fails)
    assert not any('sha256' in f for f in fails)


def test_kind_column_and_late_effective_date(tmp_path):
    csv = tmp_path / 'a.csv'
    csv.write_text(
        'law,article_id,title,deleted,text,kind,effective_date\n'
        '근로기준법,제1조,목적,0,본문,법률,2026-01-01\n'
        '근로기준법 시행령,제1조,목적,0,본문,시행령,2026-11-01\n',
        encoding='utf-8-sig',
    )
    m = {
        'articles_sha256': manifest.sha256(csv),
        'articles_total': 2,
        'collected_date': '2026-10-20',
        'articles_by_kind': {'법률': 1, '시행령': 1},
    }
    out = manifest.verify(csv, m)
    assert levels(out) == {'OK', 'WARN'}
    assert any('수집일(2026-10-20)보다 늦은 조문 1개' in msg for lv, msg in out if lv == 'WARN')
    m['articles_by_kind'] = {'법률': 2}
    assert any('종류별' in msg for lv, msg in manifest.verify(csv, m) if lv == 'FAIL')


def test_missing_manifest_only_warns(tmp_path, capsys):
    csv = tmp_path / 'v4.csv'
    shutil.copy(V4_ARTICLES, csv)
    assert manifest.load(csv) is None and manifest.check(csv) is None
    out = capsys.readouterr().out
    assert '경고' in out and '매니페스트' in out
    (tmp_path / manifest.NAME).write_text(json.dumps({'articles_file': 'other.csv'}), encoding='utf-8')
    assert manifest.load(csv) is None  # a manifest describing another CSV is not applied


# ---- check_deploy ----
def test_check_deploy_pass_and_fail(env, tmp_path):
    ok = check_deploy.run()
    assert any(lv == 'INFO' and '매니페스트: dataset v4 · 기준일' in m for lv, m in ok)
    assert not any(lv == 'FAIL' and ('sha256' in m or '매니페스트' in m) for lv, m in ok)
    env.setenv('LAWBOT_V4_ARTICLES', str(copy_v4(tmp_path, one_char)))
    fails = [m for lv, m in check_deploy.run() if lv == 'FAIL']
    assert any(m.startswith('조문 CSV sha256') for m in fails)


def test_check_deploy_warns_without_manifest(env, tmp_path):
    shutil.copy(V4_ARTICLES, tmp_path / 'v4.csv')
    env.setenv('LAWBOT_V4_ARTICLES', str(tmp_path / 'v4.csv'))
    out = check_deploy.run()
    assert any(lv == 'WARN' and '매니페스트 없음' in m for lv, m in out)


# ---- Web app startup (load_app) ----
def test_load_app_refuses_changed_csv(env, tmp_path):
    env.setattr(service, 'Retriever', FakeRetriever)
    env.setattr(service, 'LLM', FakeLLM)
    env.setenv('LAWBOT_PROFILE', 'v4')
    env.setenv('LAWBOT_V4_ARTICLES', str(copy_v4(tmp_path, one_char)))
    FakeRetriever.created = 0
    with pytest.raises(RuntimeError, match='매니페스트와 다릅니다'):
        service.load_app()
    assert FakeRetriever.created == 0  # rejected before connecting to the model server and building the index
    env.setenv('LAWBOT_V4_ARTICLES', str(copy_v4(tmp_path)))
    assert service.load_app().profile.name == 'v4'


def test_decree_csv_kinds():
    """The 812-article CSV (kind column: law, decree, rule) is described by manifest_decree.json in the same folder (decree attachment).

    The existing manifest.json still describes the 415-article CSV.
    """
    import pandas as pd

    decree = V4_ARTICLES.with_name('law_articles_v4_decree.csv')
    m = manifest.load(decree)
    assert m is not None and manifest.path_for(decree).name == 'manifest_decree.json'
    assert (
        manifest.load(V4_ARTICLES)['articles_total'] == 415 and manifest.path_for(V4_ARTICLES).name == 'manifest.json'
    )
    live = pd.read_csv(decree, encoding='utf-8-sig').query('deleted == 0')
    by_kind = live['kind'].value_counts().to_dict()
    assert by_kind == m['articles_by_kind'] == {'법률': 415, '시행령': 273, '시행규칙': 124}
    assert (m['articles_total'], m['dataset_version'], m['reference_date']) == (812, 'v4-decree', '2026-10-20')
    assert m['trained_on'] == {'embedding': 'v4', 'fast_lora': 'v4'}  # the embedding model and 4B are not retrained
    assert levels(manifest.verify(decree, m)) == {'OK'}
    assert (
        manifest.kinds_text(m) == '법률 415 · 시행령 273 · 시행규칙 124'
        and manifest.kinds_text(manifest.load(V4_ARTICLES)) == ''
    )
    bad = m | {'articles_by_kind': {'법률': 812}}  # when the v4 manifest is copied as is
    assert any('종류별' in msg for lv, msg in manifest.verify(decree, bad) if lv == 'FAIL')
    bad = m | {'articles_total': 415}
    assert any('비삭제' in msg for lv, msg in manifest.verify(decree, bad) if lv == 'FAIL')


def test_manifest_extra_files(tmp_path):
    """Pick the manifest_*.json in the folder whose articles_file matches; two manifests for the same CSV are an error."""
    import json

    import pytest

    (tmp_path / 'a.csv').write_text('x'), (tmp_path / 'b.csv').write_text('x')
    (tmp_path / 'manifest.json').write_text(json.dumps({'articles_file': 'a.csv', 'dataset_version': 'A'}))
    (tmp_path / 'manifest_b.json').write_text(json.dumps({'articles_file': 'b.csv', 'dataset_version': 'B'}))
    assert manifest.load(tmp_path / 'a.csv')['dataset_version'] == 'A'
    assert manifest.load(tmp_path / 'b.csv')['dataset_version'] == 'B'
    assert manifest.load(tmp_path / 'c.csv') is None and manifest.path_for(tmp_path / 'c.csv').name == 'manifest.json'
    (tmp_path / 'manifest_b2.json').write_text(json.dumps({'articles_file': 'b.csv'}))
    with pytest.raises(RuntimeError, match='여러 개'):
        manifest.load(tmp_path / 'b.csv')
