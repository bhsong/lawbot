"""Reindex command (lawbot_tools.reindex): check the new article CSV -> manifest -> embedding cache -> restart notice."""

import json
import shutil

import pandas as pd
import pytest

from lawbot import embed_cache, manifest
from lawbot.paths import V4_ARTICLES, V4_DECREE_ARTICLES
from lawbot_tools import reindex

E = dict(encoding='utf-8-sig')


@pytest.fixture
def folder(tmp_path):
    """A folder with an article CSV and manifest, like data/v4 (a copy)."""
    d = tmp_path / 'v4'
    d.mkdir()
    for f in (V4_ARTICLES, V4_ARTICLES.with_name('manifest.json')):
        shutil.copy(f, d / f.name)
    return d


def amend(csv, n_new=1):
    """Mimic an amendment: change the text of one article and add ``n_new`` new articles to the Labor Standards Act."""
    d = pd.read_csv(csv, **E)
    d.loc[0, 'text'] = d.loc[0, 'text'] + ' (개정)'
    new = [
        d.iloc[0].to_dict() | {'article_id': f'근로기준법 제{900 + i}조', 'article_no': f'제{900 + i}조'}
        for i in range(n_new)
    ]
    pd.concat([d, pd.DataFrame(new)], ignore_index=True).to_csv(csv, index=False, encoding='utf-8-sig')


ARGS = ['--dataset-version', 'v4.1', '--reference-date', '2026-12-08', '--no-cache']


def test_amended_csv_gets_new_manifest_and_old_is_kept(folder, capsys):
    csv = folder / V4_ARTICLES.name
    before = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    amend(csv)
    with pytest.raises(RuntimeError, match='매니페스트와 다릅니다'):
        manifest.check(csv)  # the web app refuses to start in this state
    assert reindex.main([str(csv), *ARGS]) == 0
    m = manifest.check(csv)  # passes now
    assert (m['dataset_version'], m['reference_date'], m['articles_total']) == ('v4.1', '2026-12-08', 416)
    assert m['articles_by_law']['근로기준법'] == 131 and m['source'] == before['source']
    assert m['trained_on'] == before['trained_on']  # the data version the model was trained on stays unchanged
    assert json.loads((folder / 'manifest.json.prev').read_text(encoding='utf-8')) == before
    out = capsys.readouterr().out
    assert '근로기준법 +1' in out and 'launchctl kickstart' in out and '학습한 데이터(v4)와 다릅니다' in out


@pytest.mark.parametrize(
    'breaker,needle',
    [
        (lambda d: d.drop(columns=['text']), '열 없음'),
        (lambda d: pd.concat([d, d.iloc[:1]]), '중복 조문'),
        (lambda d: d.assign(article_no=d['article_no'].where(d.index != 0, '1조')), "'제N조' 형식"),
        (lambda d: d.assign(text=d['text'].where(d.index != 0, '')), '본문이 빈'),
    ],
)
def test_bad_csv_writes_nothing(folder, capsys, breaker, needle):
    csv = folder / V4_ARTICLES.name
    breaker(pd.read_csv(csv, **E)).to_csv(csv, index=False, encoding='utf-8-sig')
    before = (folder / 'manifest.json').read_bytes()
    assert reindex.main([str(csv), *ARGS]) == 2
    assert needle in capsys.readouterr().out
    assert (folder / 'manifest.json').read_bytes() == before and not (folder / 'manifest.json.prev').exists()


def test_check_only_writes_nothing(folder, capsys):
    csv = folder / V4_ARTICLES.name
    amend(csv)
    before = (folder / 'manifest.json').read_bytes()
    assert reindex.main([str(csv), *ARGS, '--check']) == 0
    assert (folder / 'manifest.json').read_bytes() == before and 'OK' in capsys.readouterr().out


def test_new_csv_name_gets_its_own_manifest(folder):
    csv = folder / 'articles_v5.csv'
    shutil.copy(folder / V4_ARTICLES.name, csv)
    assert reindex.main([str(csv), *ARGS]) == 0
    assert (folder / 'manifest_articles_v5.json').is_file() and manifest.check(csv)['articles_file'] == csv.name
    assert manifest.load(folder / V4_ARTICLES.name)['dataset_version'] == 'v4'  # the original manifest is unchanged


def test_builds_embedding_cache_with_model_server(folder, env, tmp_path, model_server):
    # with a prebuilt cache, a web app restart embeds only the one check vector
    from conftest import TEST_TOKEN  # noqa: F401 (fake model server settings from conftest)

    csv = folder / V4_ARTICLES.name
    amend(csv)
    env.setenv('LAWBOT_EMBED_CACHE', '1')
    env.setattr(embed_cache, 'CACHE_DIR', tmp_path / 'cache')
    env.setattr(reindex, 'ModelServerClient', model_server)
    assert reindex.main([str(csv), '--dataset-version', 'v4.1', '--reference-date', '2026-12-08']) == 0
    files = list((tmp_path / 'cache').glob('*.npz'))
    assert len(files) == 1
    calls = [c for c in model_server.instances[-1].calls if c[0] == 'embed']
    assert [c[2] for c in calls] == [416, 1]  # all documents + check vector


def test_reindex_loads_env_file_and_keeps_exported_values(folder, env, tmp_path, model_server):
    from conftest import TEST_TOKEN

    source = tmp_path / 'reindex.env'
    source.write_text(f'LAWBOT_MODEL_TOKEN={TEST_TOKEN}\nLAWBOT_EMBED_CACHE=0\n', encoding='utf-8')
    env.setenv('LAWBOT_ENV_FILE', str(source))
    env.delenv('LAWBOT_MODEL_TOKEN')
    env.setenv('LAWBOT_EMBED_CACHE', '1')
    env.setattr(embed_cache, 'CACHE_DIR', tmp_path / 'cache')
    env.setattr(reindex, 'ModelServerClient', model_server)
    assert reindex.main([str(folder / V4_ARTICLES.name), *ARGS[:-1]]) == 0
    assert len(list((tmp_path / 'cache').glob('*.npz'))) == 1
    env.delenv('LAWBOT_MODEL_TOKEN', raising=False)


def test_decree_cache_uses_the_decree_max_seq_setting(env, tmp_path, model_server):
    """The decree cache uses the web app's max_seq (LAWBOT_DECREE_MAX_SEQ).

    Building it with a constant 3072 would make the web app ignore the cache and re-embed.
    """
    d = tmp_path / 'v4'
    d.mkdir()
    for f in (V4_DECREE_ARTICLES, V4_DECREE_ARTICLES.with_name('manifest_decree.json')):
        shutil.copy(f, d / f.name)
    env.setenv('LAWBOT_EMBED_CACHE', '1')
    env.setenv('LAWBOT_RERANKER_ENABLED', '1')
    env.setenv('LAWBOT_DECREE_ENABLED', '1')
    env.setenv('LAWBOT_MAX_SEQ', '2560')
    env.setenv('LAWBOT_DECREE_MAX_SEQ', '5120')
    env.setattr(embed_cache, 'CACHE_DIR', tmp_path / 'cache')
    env.setattr(reindex, 'ModelServerClient', model_server)
    assert reindex.main([str(d / V4_DECREE_ARTICLES.name), *ARGS[:-1]]) == 0
    calls = [c for c in model_server.instances[-1].calls if c[0] == 'embed']
    # excluding the single check-vector call
    assert [(c[2], c[4]) for c in calls if c[2] > 1] == [(415, 2560), (397, 5120)]


def test_decree_csv(tmp_path):
    d = tmp_path / 'v4'
    d.mkdir()
    for f in (V4_DECREE_ARTICLES, V4_DECREE_ARTICLES.with_name('manifest_decree.json')):
        shutil.copy(f, d / f.name)
    before = json.loads((d / 'manifest_decree.json').read_text(encoding='utf-8'))
    assert reindex.main([str(d / V4_DECREE_ARTICLES.name), *ARGS]) == 0
    m = manifest.check(d / V4_DECREE_ARTICLES.name)
    assert m['articles_by_kind'] == {'법률': 415, '시행령': 273, '시행규칙': 124}
    # per-law article counts are used even with a kind column (21 documents)
    assert m['articles_by_law'] == before['articles_by_law']
    assert list(m) == list(before)  # entry order matches the existing manifest
    assert (d / 'manifest_decree.json.prev').is_file()


def test_same_data_rewrites_identical_manifest_except_source_ref(tmp_path):
    """When the generator rebuilds a CSV with the same text and the data version and date are kept, only sha256 and source.ref change in the manifest."""
    d = tmp_path / 'v4'
    d.mkdir()
    for f in (V4_DECREE_ARTICLES, V4_DECREE_ARTICLES.with_name('manifest_decree.json')):
        shutil.copy(f, d / f.name)
    before = (d / 'manifest_decree.json').read_text(encoding='utf-8')
    old = json.loads(before)
    args = ['--dataset-version', old['dataset_version'], '--reference-date', old['reference_date']]
    args += ['--collected-date', old['collected_date'], '--source-ref', 'abc123', '--no-cache']
    assert reindex.main([str(d / V4_DECREE_ARTICLES.name), *args]) == 0
    after = (d / 'manifest_decree.json').read_text(encoding='utf-8')
    m = json.loads(after)
    assert m['source'] == {**old['source'], 'ref': 'abc123'}
    assert after == before.replace(json.dumps(old['source']['ref']), '"abc123"', 1)


def test_check_deploy_follows_new_manifest(folder, env):
    # after reindexing, check_deploy passes even for a CSV with more articles (expected counts come from the manifest)
    from lawbot import check_deploy, deploy

    csv = folder / V4_ARTICLES.name
    amend(csv)
    env.setenv('LAWBOT_V4_ARTICLES', str(csv))
    p = deploy.get_profile()
    out = []
    check_deploy.check_articles(p, out)
    assert out[0][0] == 'FAIL' and '(기대 415)' in out[0][1]
    assert reindex.main([str(csv), *ARGS]) == 0
    out = []
    check_deploy.check_articles(p, out)
    assert out[0][0] == 'OK' and '416개 (기대 416)' in out[0][1]


def test_addendum_article_numbers_are_valid(folder, capsys):
    """Supplementary special-case rows of the generator (article_no '부칙<제N호>제M조') are valid numbers; automatic updates (lawbot-articles-update) use this check too."""
    from types import SimpleNamespace

    from lawbot import check_deploy

    csv = folder / V4_ARTICLES.name
    d = pd.read_csv(csv, **E)
    row = d.iloc[0].to_dict() | {'article_id': '근로기준법 부칙<제100호>제2조', 'article_no': '부칙<제100호>제2조'}
    pd.concat([d, pd.DataFrame([row])], ignore_index=True).to_csv(csv, index=False, encoding='utf-8-sig')
    errors, live = reindex.validate(csv)
    assert errors == [] and len(live) == 416
    out = []
    check_deploy.check_articles(SimpleNamespace(articles=csv), out)
    assert not [m for lv, m in out if lv == 'FAIL' and '형식' in m], out
