"""Law data manifest: version, reference date, source, article counts and sha256 of an article CSV.

The manifest is manifest.json next to the article CSV. A folder with several article CSVs adds
manifest_<name>.json files (v4 812 articles: data/v4/manifest_decree.json); the manifest whose
articles_file names the CSV is chosen (manifest.json first, then manifest_*.json by name).
Checked by the web app's load_app (refuses to run on mismatch) and check_deploy (PASS/FAIL). Article data
lives only in the web app. The search index is not a file but is built at web app startup from model server
embeddings, so the manifest records the dataset_version the embedding model and the 4B LoRA were trained on.
"""
# pyright: reportAttributeAccessIssue=false, reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# the pyright line above: pandas stubs wrongly infer filter results as ndarray; other checks in this file still apply

import hashlib
import json
from io import BytesIO

from lawbot_common.logs import logger

log = logger('lawbot', 'lawbot')

NAME = 'manifest.json'
DEFAULT_KIND = '법률'  # article CSVs without a kind column are all laws


def _candidates(articles):
    d = articles.parent
    return [p for p in [d / NAME] + sorted(d.glob('manifest_*.json')) if p.is_file()]


def _find(articles):
    """Return (path, dict) or None. Raises when several manifests describe the same CSV, since it is unclear which to trust."""
    found = []
    for p in _candidates(articles):
        m = json.loads(p.read_text(encoding='utf-8'))
        if m.get('articles_file') == articles.name:
            found.append((p, m))
    if len(found) > 1:
        raise RuntimeError(f'조문 CSV {articles.name}의 매니페스트가 여러 개입니다: {[p.name for p, _ in found]}')
    return found[0] if found else None


def path_for(articles):
    """Return the manifest path for that CSV (the default manifest.json path when none exists, for messages)."""
    f = _find(articles)
    return f[0] if f else articles.parent / NAME


def load(articles):
    """Return the manifest dict for an article CSV path, or None when no manifest describes it."""
    f = _find(articles)
    return f[1] if f else None


def for_app(app):
    """Use the startup manifest in DB mode and retain live file reads in CSV mode."""
    if getattr(app, 'corpus_release_id', None):
        return app.corpus_manifest
    return load(app.profile.articles)


def sha256(articles):
    raw = articles if isinstance(articles, bytes) else articles.read_bytes()
    return hashlib.sha256(raw).hexdigest()


def summary(m):
    """The dataset field of the model server /info (None if absent), compared with the web app's manifest."""
    if m is None:
        return None
    return {k: m.get(k) for k in ('dataset_version', 'reference_date', 'articles_sha256')}


def kinds_text(m):
    """Return '법률 415 · 시행령 273 · 시행규칙 124' when articles_by_kind has kinds other than law, otherwise ''."""
    by = (m or {}).get('articles_by_kind') or {}
    if set(by) <= {DEFAULT_KIND}:
        return ''
    order = [DEFAULT_KIND, '시행령', '시행규칙']
    return ' · '.join(f'{k} {by[k]}' for k in sorted(by, key=lambda k: (order.index(k) if k in order else 9, k)))


def verify(articles, m):
    """Return [(level, message)]. Levels: OK, FAIL (hash or count mismatch), WARN (articles effective after the collection date)."""
    import pandas as pd

    out = []
    digest = sha256(articles)
    out.append(
        (
            'OK' if digest == m['articles_sha256'] else 'FAIL',
            f'조문 CSV sha256 {digest[:12]} (매니페스트 {m["articles_sha256"][:12]})',
        )
    )
    law = pd.read_csv(BytesIO(articles) if isinstance(articles, bytes) else articles, encoding='utf-8-sig')
    live = law[law['deleted'] == 0]
    out.append(
        (
            'OK' if len(live) == m['articles_total'] else 'FAIL',
            f'비삭제 조문 {len(live)}개 (매니페스트 {m["articles_total"]})',
        )
    )
    if 'articles_by_law' in m:
        got = live['law'].value_counts().to_dict() if 'law' in live else {}
        out.append(
            (
                'OK' if got == m['articles_by_law'] else 'FAIL',
                '법령별 조문 수 '
                + ('일치' if got == m['articles_by_law'] else f'다름: CSV {got} / 매니페스트 {m["articles_by_law"]}'),
            )
        )
    if 'articles_by_kind' in m:
        got = live['kind'].value_counts().to_dict() if 'kind' in live else {DEFAULT_KIND: len(live)}
        out.append(
            (
                'OK' if got == m['articles_by_kind'] else 'FAIL',
                '종류별 조문 수 '
                + ('일치' if got == m['articles_by_kind'] else f'다름: CSV {got} / 매니페스트 {m["articles_by_kind"]}'),
            )
        )
    if m.get('collected_date') and 'effective_date' in live:
        late = live[live['effective_date'].astype(str) > m['collected_date']]
        if len(late):
            ids = (late['article_id'].astype(str)).head().tolist()
            out.append(
                (
                    'WARN',
                    f'시행일이 수집일({m["collected_date"]})보다 늦은 조문 {len(late)}개: {ids} (미래 시행 조문인지 확인)',
                )
            )
    return out


def describe(m):
    """One-line summary (check_deploy and logs)."""
    return (
        f'dataset {m["dataset_version"]} · 기준일 {m["reference_date"]}'
        + (f' · {kinds_text(m)}' if kinds_text(m) else '')
        + (f' · 수집일 {m["collected_date"]}' if m.get('collected_date') else '')
        + (f' · 출처 {m["source"]["name"]}' if m.get('source') else '')
    )


def check(articles, m=None, *, name=None):
    """For the web app's load_app: raise RuntimeError on mismatch, only warn when there is no manifest.

    Returns the manifest dict or None.
    """
    if m is None:
        m = load(articles)
    if m is None:
        log.warning(
            f'경고: 조문 CSV {articles.name}의 매니페스트({path_for(articles)})가 없어 데이터 버전을 확인하지 않습니다'
        )
        return None
    out = verify(articles, m)
    fails = [msg for level, msg in out if level == 'FAIL']
    if fails:
        raise RuntimeError(
            f'조문 CSV가 매니페스트와 다릅니다 ({name or articles}):\n- '
            + '\n- '.join(fails)
            + '\nCSV를 바꿨다면 manifest.json도 새 dataset_version으로 갱신하세요. '
            'uv run python -m lawbot.check_deploy로 확인'
        )
    for level, msg in out:
        if level == 'WARN':
            log.warning(f'경고: {msg}')
    return m
