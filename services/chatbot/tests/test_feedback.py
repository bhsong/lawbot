"""Answer feedback: turn records, saved rows, review and export (fake models; feedback files only under tmp_path).

UI buttons and HTTP routes are covered by test_web.py, on-screen display by the frontend Vitest suite.
"""

import hashlib
import json
import stat
import subprocess
import sys
import threading

import pandas as pd
import pytest

import lawbot.service as service
from chat_support import run
from fakes import FakeLLM, FakeRetriever
from lawbot import feedback, settings, web
from lawbot.db import migrate
from lawbot.db.connection import connect
from lawbot.db.feedback_import import prepare_feedback, write_feedback
from lawbot.paths import ROOT
from lawbot_tools import feedback_export, feedback_review

QUESTION = '해고 예고 없이 해고되면 어떻게 하나요 고유문구XYZ'
CHUNKS = ['【결론】\n예고해야', ' 합니다.\n\n【근거 조문】\n근로기준법 제26조\n\n【설명】\n- 설명']
LEGACY_KEYS = set(
    'feedback_id turn_id ts label reason question hits system answer_raw answer_shown model refused '
    'n_cited citations timing decree n_decree instance mode profile dataset_version commit request_id'.split()
)


@pytest.fixture
def feedback_db(env, tmp_path):
    from conftest import set_auth

    path = tmp_path / 'private' / 'lawbot.db'
    migrate.init(path)
    set_auth(env)
    env.setenv('LAWBOT_FEEDBACK', '1')
    env.setenv('LAWBOT_DB', str(path))
    env.setattr(feedback, 'DEFAULT_DIR', tmp_path / 'fallback')
    return path, settings.load(web=True).feedback


def local_app(env):
    env.setattr(FakeLLM, 'chunks', CHUNKS)
    env.setattr(service, 'Retriever', FakeRetriever)
    env.setattr(service, 'LLM', FakeLLM)
    return service.load_app()


def lines(folder):
    return [
        json.loads(x)
        for f in sorted(folder.glob('feedback_*.jsonl'))
        for x in f.read_text(encoding='utf-8').splitlines()
    ]


def turn(a, fb, question=QUESTION, session='s1'):
    """Run one turn and return (turn_id, screen text), remembering the finished turn at the session's next index like the web app."""
    done = run(a, question, remember=lambda record: fb.remember_turn(session, record)).done
    return done['turn_id'], done['text']


# ---- T1-T3: on and off, reasons shown on screen ----
def test_disabled_by_default(env, tmp_path):
    assert feedback.from_env() is None
    assert web.config_data(local_app(env), None)['feedback'] == {'enabled': False, 'reasons': []}  # no buttons
    env.setenv('LAWBOT_FEEDBACK', 'yes')
    with pytest.raises(ValueError, match='LAWBOT_FEEDBACK'):
        feedback.enabled()


def test_reasons_offered_to_screen(env, tmp_path):
    cfg = web.config_data(local_app(env), feedback.Feedback(tmp_path))['feedback']
    assert cfg['enabled'] and [(r['label'], r['value']) for r in cfg['reasons']] == [
        ('검색 오류', 'retrieval'),
        ('답변 오류', 'answer'),
        ('불필요한 거절', 'false_refusal'),
        ('기타', 'other'),
    ]  # no 👎 (👍 and flag only)


# ---- T4-T5: saved records ----
def test_like_saves_full_turn(env, feedback_db):
    a = local_app(env)
    path, fb = feedback_db
    tid, shown = turn(a, fb)
    expected = list(service.ask(a, QUESTION))[-1]
    row = fb.save('s1', tid, 'like')
    assert row is not None
    with connect(path) as conn:
        stored = conn.execute(
            'SELECT record, origin, question, articles_sha256, corpus_release_id, commit_sha FROM feedbacks'
        ).fetchall()
    assert len(stored) == 1
    record, origin, question, digest, release, commit_sha = stored[0]
    assert json.loads(record) == row and LEGACY_KEYS <= row.keys()
    assert (origin, question, digest, release, commit_sha) == (
        'web',
        QUESTION,
        row['articles_sha256'],
        None,
        row['commit'],
    )
    assert not (path.parent.parent / 'fallback').exists()
    assert (row['label'], row['reason'], row['question'], row['model'], row['turn_id']) == (
        'like',
        None,
        QUESTION,
        'pro',
        tid,
    )
    assert 'fmt' not in row
    assert row['hits'] == expected[1] and row['answer_raw'] == expected[2]
    assert row['system'] == service.system_text(a.profile)  # Pro concise system file
    assert row['answer_shown'] == shown != row['answer_raw']  # concise form: screen text is post-processed
    assert row['refused'] is False and row['citations'] == [
        {'law': '근로기준법', 'article_id': '제26조', 'verdict': 'ok'}
    ]
    assert (row['mode'], row['profile'], row['dataset_version']) == ('api', 'v4', 'v4')
    assert row['request_id'] and row['timing']['total'] is not None
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True, timeout=10)
    # the checked-out commit, or None when the checkout has no commit (e.g. an archive unpacked into a new repo)
    assert row['commit'] == (head.stdout.strip() if head.returncode == 0 else None)
    assert row['articles_sha256'] == hashlib.sha256(a.profile.articles.read_bytes()).hexdigest()
    assert row['emb_model'] == a.profile.emb_model and row['rerank_model'] is None
    assert row['chat_model'] == a.profile.model.model and row['corpus_release_id'] is None
    assert row['system_sha256'] == hashlib.sha256(row['system'].encode()).hexdigest()


def test_turn_provenance_matches_loaded_csv_and_system(env, tmp_path):
    csv_path, system_path = tmp_path / 'articles.csv', tmp_path / 'system.md'
    csv = (ROOT / 'data/v4/articles_v4.csv').read_bytes()
    csv_path.write_bytes(csv)
    system_path.write_text('initial system')
    env.setenv('LAWBOT_V4_ARTICLES', str(csv_path))
    env.setenv('LAWBOT_PRO_SYSTEM', str(system_path))

    class ProvenanceLLM(FakeLLM):
        def stream(self, question, hits, system=None):
            from lawbot.llm import response

            yield response(f'【결론】예고해야 합니다.\n【근거 조문】\n{hits[0]["law"]} {hits[0]["article_id"]}')

    env.setattr(service, 'LLM', ProvenanceLLM)
    a = service.load_app()
    assert a.llm.system == 'initial system'
    csv_path.write_bytes(csv + b'\n')
    system_path.write_text('edited system')
    fb = feedback.Feedback(tmp_path / 'fb')
    tid, _ = turn(a, fb)
    row = fb.save('s1', tid, 'like')
    assert row['system'] == 'initial system'
    assert row['system_sha256'] == hashlib.sha256(b'initial system').hexdigest()
    assert row['articles_sha256'] == hashlib.sha256(csv).hexdigest()


def test_labels_reasons_and_dedup(env, tmp_path):
    a = local_app(env)
    fb = feedback.Feedback(tmp_path)
    first, _ = turn(a, fb)
    second, _ = turn(a, fb, question='두 번째 질문')
    t = 100.0
    for label, reason in (
        ('like', None),
        ('flag', 'retrieval'),
        ('flag', 'answer'),
        ('flag', 'false_refusal'),
        ('flag', 'other'),
        ('cleared', None),
    ):
        row = fb.save('s1', second, label, reason, now=t)
        assert (row['label'], row['reason'], row['question']) == (label, reason, '두 번째 질문')
        assert fb.save('s1', second, label, reason, now=t + 0.5) is None  # the same button right away is saved once
        t += 10
    assert fb.save('s1', second, 'like', now=t + 2.5) is not None  # saved again after 2 seconds
    old = fb.save('s1', first, 'flag', 'answer', now=t)  # buttons on an earlier answer use that answer's turn_id
    assert old['question'] == QUESTION and old['turn_id'] == first != second
    for label, reason in (('dislike', None), ('flag', '기타'), ('flag', None), ('like', 'answer')):
        with pytest.raises(ValueError):
            fb.save('s1', second, label, reason)
    assert len(lines(tmp_path)) == 8


def test_folder_made_only_when_saving(env, tmp_path):
    """With feedback on, no file or folder is created before a button is pressed."""
    from conftest import set_auth

    set_auth(env)
    env.setenv('LAWBOT_FEEDBACK', '1')
    env.setenv('LAWBOT_FEEDBACK_DIR', str(tmp_path / 'fb'))
    env.setattr(web, 'load_app', lambda *a: local_app(env))
    env.setattr(web, 'require_build', lambda dist: None)
    env.setattr(web.uvicorn, 'run', lambda *a, **kw: None)
    web.main([])
    assert not (tmp_path / 'fb').exists()


def test_unconfigured_db_keeps_legacy_jsonl(env, tmp_path):
    from conftest import set_auth

    set_auth(env)
    env.setenv('LAWBOT_FEEDBACK', '1')
    env.setenv('LAWBOT_FEEDBACK_DIR', str(tmp_path))
    cfg = settings.load(web=True)
    tid, _ = turn(local_app(env), cfg.feedback)
    row = cfg.feedback.save('s1', tid, 'like')
    assert cfg.db is None and lines(tmp_path) == [row]


# ---- T6: answers without a record ----
def test_unknown_turn_not_saved(env, tmp_path, capsys):
    a = local_app(env)
    fb = feedback.Feedback(tmp_path)
    tid, _ = turn(a, fb)
    restarted = feedback.Feedback(tmp_path)  # app restart: no in-memory record
    for store, session in ((restarted, 's1'), (fb, 's2')):  # another session
        with pytest.raises(LookupError):
            store.save(session, tid, 'like')
    assert lines(tmp_path) == []
    out = capsys.readouterr().out
    assert '고유문구XYZ' not in out and '예고해야' not in out  # no question or answer on the console


def test_retry_is_a_new_turn(env, tmp_path):
    a = local_app(env)
    fb = feedback.Feedback(tmp_path)
    t1, _ = turn(a, fb)
    t2, _ = turn(a, fb, question='고쳐 쓴 질문')  # ask again or edit the question: a new turn
    assert t1 != t2
    assert fb.save('s1', t2, 'like')['question'] == '고쳐 쓴 질문'
    assert fb.save('s1', t1, 'like')['question'] == QUESTION


def test_memory_limits(env, tmp_path):
    fb = feedback.Feedback(tmp_path)
    rec = {'request_id': 'r'}
    for n in range(feedback.TURNS_PER_SESSION + 5):
        fb.remember('s', n, rec)
    assert len(fb.turns['s']) == feedback.TURNS_PER_SESSION and 0 not in fb.turns['s']
    for i in range(feedback.MAX_SESSIONS + 3):
        fb.remember_turn(f'x{i}', rec)
    assert len(fb.turns) == len(fb.counts) == feedback.MAX_SESSIONS and 's' not in fb.turns


# ---- T7: storage folder and permissions ----
def test_dir_must_be_ignored(env, tmp_path):
    feedback.check_private(ROOT / 'feedback')  # gitignore
    feedback.check_private(tmp_path / 'fb')  # outside the repo
    with pytest.raises(RuntimeError, match='gitignore'):
        feedback.check_private(ROOT / 'services' / 'fb_test')
    env.setenv('LAWBOT_FEEDBACK', '1')
    env.setenv('LAWBOT_FEEDBACK_DIR', 'docs/fb')  # relative paths are resolved against the repo root
    with pytest.raises(RuntimeError, match='실행을 거부'):
        feedback.from_env()
    env.delenv('LAWBOT_FEEDBACK_DIR')
    assert feedback.from_env().folder == ROOT / 'feedback'
    assert not (ROOT / 'services' / 'fb_test').exists()


def test_file_mode_600(env, tmp_path):
    fb = feedback.Feedback(tmp_path / 'fb')
    fb.write({'a': 1})
    [f] = (tmp_path / 'fb').glob('feedback_*.jsonl')
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / 'fb').stat().st_mode) == 0o700


# ---- T8: import ----


def test_feedback_module_has_no_model_imports():
    code = (
        'import sys, lawbot.feedback, lawbot_tools.feedback_review\n'
        "print(','.join(m for m in ('mlx', 'mlx_lm', 'torch', 'sentence_transformers', 'fastapi', 'lawbot.llm') "
        'if m in sys.modules))'
    )
    out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ''


# ---- T10: concurrent writes ----
def test_concurrent_writes_do_not_interleave(tmp_path):
    fb = feedback.Feedback(tmp_path)
    big = '가' * 200_000
    threads = [
        threading.Thread(target=lambda i=i: [fb.write({'i': i, 'j': j, 'x': big}) for j in range(5)]) for i in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = lines(tmp_path)
    assert len(rows) == 20 and all(r['x'] == big for r in rows)


# ---- T9: review ----
def fb_row(fid, question, label='like', reason=None, ts='2026-11-01T10:00:00', turn=None, profile='v4', hits=None):
    hits = hits or [
        {
            'law': '근로기준법',
            'article_id': '제26조',
            'title': '해고의 예고',
            'score': 0.9,
            'doc': '근로기준법 제26조(해고의 예고)\n본문',
        }
    ]
    return {
        'feedback_id': fid,
        'turn_id': turn or fid,
        'ts': ts,
        'label': label,
        'reason': reason,
        'question': question,
        'hits': hits,
        'system': 'S',
        'answer_raw': '【결론】\n답',
        'answer_shown': '답',
        'model': 'pro',
        'refused': False,
        'profile': profile,
    }


def write_rows(folder, rows, name='feedback_2026-11.jsonl'):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(
        ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows) + '{"깨진', encoding='utf-8'
    )


def test_review_db_keeps_legacy_csv_and_latest_rules(env, tmp_path):
    rows = [
        fb_row('first', '첫 질문', turn='one'),
        fb_row('cleared', '두 번째 질문', 'cleared', ts='2026-11-01T10:00:01', turn='two'),
        fb_row('tie-winner', '첫 질문', 'flag', 'answer', turn='one'),
        fb_row('earlier', '두 번째 질문', turn='two'),
        fb_row('third', '세 번째 질문', turn='three'),
    ]
    source = tmp_path / 'source'
    write_rows(source, rows)
    path = tmp_path / 'private' / 'lawbot.db'
    migrate.init(path)
    with connect(path, write=True) as conn:
        write_feedback(conn, prepare_feedback(list(source.glob('*.jsonl'))))

    env.setattr(feedback_review, 'eval_sets', lambda: [])
    from_jsonl, from_db = tmp_path / 'jsonl.csv', tmp_path / 'db.csv'
    feedback_review.main([str(source), '--out', str(from_jsonl)])
    feedback_review.main(['--db', str(path), '--out', str(from_db)])
    assert from_db.read_bytes() == from_jsonl.read_bytes()
    assert from_db.with_suffix('.jsonl').read_bytes() == from_jsonl.with_suffix('.jsonl').read_bytes()
    assert pd.read_csv(from_db).feedback_id.tolist() == ['tie-winner', 'third']


EVALS = [
    ('v4_test', 'Q0001', '회사가 해고 예고를 안 했어요. 어떻게 하나요?'),
    ('oos', 'OOS001', '내일 서울 날씨 어때요?'),
]


def test_review_dedup_and_overlap(env, tmp_path):
    write_rows(
        tmp_path / 'prod',
        [
            fb_row('a', '회사가 해고 예고를 안 했어요. 어떻게 하나요?'),  # same as an evaluation question
            fb_row('b', '회사가  해고예고를 안했어요 어떻게하나요'),  # differs only in spaces and punctuation
            fb_row('c', '회사가 해고 예고를 안 했어요. 어떻게 하나여?'),  # similarity 0.9 or more
            fb_row('d1', '연차휴가는 며칠인가요?', ts='2026-11-01T10:00:00', turn='t'),
            fb_row(
                'd2', '연차휴가는 며칠인가요?', 'flag', 'retrieval', ts='2026-11-01T10:00:05', turn='t'
            ),  # same turn: the last one
            fb_row('e1', '퇴직금은 언제 주나요?', turn='u'),
            fb_row('e2', '퇴직금은 언제 주나요?', 'cleared', turn='u', ts='2026-11-01T11:00:00'),
        ],
    )  # cleared: dropped
    write_rows(tmp_path / 'dev', [fb_row('f', '야간 근로 수당은?')])
    out = tmp_path / 'feedback_review_2026-11-30.csv'
    lines_ = feedback_review.review([tmp_path / 'prod', tmp_path / 'dev'], out, evals=EVALS)
    d = pd.read_csv(out, dtype=str, keep_default_na=False, encoding='utf-8-sig')
    assert sorted(d['feedback_id']) == ['d2', 'f']
    assert list(d.columns[-4:]) == ['h_ok', 'h_gold', 'h_scope', 'h_note'] and d.loc[0, 'hits'] == '근로기준법 제26조'
    text = '\n'.join(lines_)
    assert '평가 데이터와 겹쳐 뺌 3 (완전 일치 2, 유사도 0.9 이상 1)' in text and 'v4_test:Q0001' in text
    assert '깨진 줄 2' in text and '선택 해제로 뺌 1' in text
    assert '회사가' not in text  # no question text in the output
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert len(feedback_review.companion(out).read_text(encoding='utf-8').splitlines()) == 2
    d.loc[d.feedback_id == 'f', 'h_ok'] = '맞음'  # rerunning keeps the cells a person filled in
    d.to_csv(tmp_path / 'prev.csv', index=False, encoding='utf-8-sig')
    feedback_review.review([tmp_path / 'prod', tmp_path / 'dev'], out, keep=tmp_path / 'prev.csv', evals=EVALS)
    d = pd.read_csv(out, dtype=str, keep_default_na=False, encoding='utf-8-sig')
    assert d.set_index('feedback_id').loc['f', 'h_ok'] == '맞음'
    with pytest.raises(RuntimeError, match='gitignore'):  # never writes to a non-ignored path inside the repo
        feedback_review.review([tmp_path / 'dev'], ROOT / 'docs' / 'review.csv', evals=EVALS)


@pytest.mark.parametrize('source', ['jsonl', 'db'])
@pytest.mark.parametrize(
    'text', ['=1+1', '+1+1', '-1+1', '@SUM(A1)', '\tformula', '\rformula', '평문', "'=1+1", ' =1+1', '']
)
def test_review_csv_escapes_external_text_only(tmp_path, source, text):
    row = fb_row('a', text)
    row.update(reason=text if source == 'jsonl' else None, model=text, fmt=text, answer_shown=text)
    row['hits'][0]['law'] = text
    folder = tmp_path / 'source'
    write_rows(folder, [row])
    db = None
    if source == 'db':
        db = tmp_path / 'private' / 'lawbot.db'
        migrate.init(db)
        with connect(db, write=True) as conn:
            write_feedback(conn, prepare_feedback(list(folder.glob('*.jsonl'))))
    keep = tmp_path / 'keep.csv'
    human = dict(zip(feedback_review.HUMAN, ['맞음', '+정답', '범위 안', '=검수 메모']))
    pd.DataFrame([{'feedback_id': 'a', **human}]).to_csv(keep, index=False, encoding='utf-8-sig')
    out = tmp_path / 'review.csv'
    feedback_review.review([folder], out, keep=keep, evals=[], db=db)
    reviewed = pd.read_csv(out, dtype=str, keep_default_na=False, encoding='utf-8-sig').iloc[0]
    expected = "'" + text if text.startswith(('=', '+', '-', '@', '\t', '\r')) else text
    assert 'fmt' not in reviewed.index
    for column in ('question', 'model', 'answer_shown'):
        assert reviewed[column] == expected
    assert reviewed['reason'] == (expected if source == 'jsonl' else '')
    hit = feedback_review.hit_keys(row)
    assert reviewed['hits'] == ("'" + hit if hit.startswith(('=', '+', '-', '@', '\t', '\r')) else hit)
    assert reviewed[list(human)].to_dict() == human
    assert json.loads(feedback_review.companion(out).read_text(encoding='utf-8')) == row


def test_review_real_eval_sets(eval_data):
    ov = feedback_review.Overlap(feedback_review.eval_sets())
    t = pd.read_csv(eval_data / 'v4/qa_full_v4.csv', encoding='utf-8-sig').merge(
        pd.read_csv(eval_data / 'v4/split_v4.csv', encoding='utf-8-sig')[['id', 'split_emb']], on='id'
    )
    test_q = t[(t.split_emb == 'test') & t.eval_cat.isin(['A_lsa', 'B_newlaw'])].iloc[0]
    assert ov.match(test_q.question + ' ') == (f'v4_test:{test_q.id}', 'exact')


def test_review_excludes_val_and_decree_sets(eval_data):
    """T13: protect the validation splits of both v4 and decree questions."""
    evals = feedback_review.eval_sets()
    ov = feedback_review.Overlap(evals)
    from lawbot_tools.eval_v4 import load_test

    v = load_test('val').iloc[0]
    assert ov.match(v.question) == (f'v4_val:{v.id}', 'exact')
    qa = pd.read_csv(eval_data / 'decree_exp/qa_decree_v4.csv', encoding='utf-8-sig').merge(
        pd.read_csv(eval_data / 'decree_exp/split_decree_v4.csv', encoding='utf-8-sig')[
            ['id', 'split_emb', 'split_sllm']
        ],
        on='id',
    )
    for split in ('val', 'test'):
        q = qa[qa.split_emb == split].iloc[0]
        assert ov.match(q.question)[0].startswith('decree_')
    ids = {i for src, i, _ in evals if src.startswith('decree_')}
    assert not ids & set(qa.loc[(qa.split_emb == 'train') & (qa.split_sllm == 'train'), 'id'])


@pytest.mark.dataset
def test_review_eval_set_sizes():
    evals = feedback_review.eval_sets()
    sources = ('v4_test', 'v4_val', 'decree_val', 'decree_test', 'v5_test', 'v5_val', 'reasoning_v5_2')
    assert {source: sum(s == source for s, _, _ in evals) for source in sources} == {
        'v4_test': 2075,
        'v4_val': 1554,  # sllm-only validation adds 444 v4 questions
        'decree_val': 625,  # and 181 decree questions
        'decree_test': 1880,
        'v5_test': 3420,
        'v5_val': 2907,  # 855 sllm-only validation questions
        'reasoning_v5_2': 32,
    }


def test_review_excludes_feedback_matching_v5_test(tmp_path):
    from lawbot_tools.eval_v4 import load_tax

    question = load_tax('test').iloc[0]
    write_rows(tmp_path / 'fb', [fb_row('v5-leak', question.question, profile='v5')])
    out = tmp_path / 'review.csv'
    summary = '\n'.join(feedback_review.review([tmp_path / 'fb'], out))
    assert f'v5-leak ↔ v5_test:{question.id} (exact)' in summary
    assert pd.read_csv(out, encoding='utf-8-sig').empty
    assert feedback_review.companion(out).read_text(encoding='utf-8') == ''


# ---- Export ----
def test_export(env, tmp_path):
    hits = [
        {
            'law': '근로기준법',
            'article_id': '제27조',
            'title': '해고사유 등의 서면통지',
            'score': 0.9,
            'doc': '근로기준법 제27조(해고사유 등의 서면통지)\n본문27',
        },
        {
            'law': '근로기준법',
            'article_id': '제26조',
            'title': '해고의 예고',
            'score': 0.8,
            'doc': '근로기준법 제26조(해고의 예고)\n본문26',
        },
    ]
    write_rows(
        tmp_path / 'fb',
        [
            fb_row('a', '질문A', hits=hits),
            fb_row('b', '질문B', 'flag', 'retrieval', hits=hits),
            fb_row('c', '질문C', 'flag', 'answer', hits=hits),
            fb_row('d', '질문D', hits=hits),
            fb_row('v1', '질문E', profile='v1', hits=hits),
        ],
    )
    out = tmp_path / 'review.csv'
    feedback_review.review([tmp_path / 'fb'], out, evals=[])
    d = pd.read_csv(out, dtype=str, keep_default_na=False, encoding='utf-8-sig').set_index('feedback_id')
    d.loc['a', ['h_ok', 'h_gold']] = ['맞음', '근로기준법제26조']  # may be written without spaces
    d.loc['b', ['h_ok', 'h_gold']] = ['틀림', '근로기준법 제26조; 근로기준법 제23조']
    d.loc['c', 'h_ok'] = '틀림'
    d.loc['v1', 'h_ok'] = '맞음'
    d.reset_index().to_csv(out, index=False, encoding='utf-8-sig')
    arts = tmp_path / 'arts.csv'
    pd.DataFrame(
        {
            'law': ['근로기준법'] * 3,
            'article_id': ['근로기준법 제23조', '근로기준법 제26조', '근로기준법 제27조'],
            'article_no': ['제23조', '제26조', '제27조'],
            'title': ['해고 등의 제한', '해고의 예고', '해고사유 등의 서면통지'],
            'deleted': 0,
            'text': ['본문23', '본문26', '본문27'],
        }
    ).to_csv(arts, index=False, encoding='utf-8-sig')
    lines_ = feedback_export.export(out, tmp_path / 'out', articles=arts)
    read = lambda n: pd.read_csv(tmp_path / 'out' / f'{n}.csv', dtype=str, keep_default_na=False, encoding='utf-8-sig')
    q, pairs, sft, kto = (read(n) for n in ('fb_questions', 'fb_emb_pairs', 'fb_sft', 'fb_kto'))
    assert sorted(q.feedback_id) == ['a', 'b', 'c']  # unreviewed d; no v1 record
    assert list(pairs.gold) == ['근로기준법 제26조', '근로기준법 제26조', '근로기준법 제23조']
    assert pairs.positive.iloc[0] == '근로기준법 제26조(해고의 예고)\n본문26'
    # only reason=retrieval makes the top retrieved article a hard negative
    assert list(pairs.negative) == ['', hits[0]['doc'], hits[0]['doc']]
    assert list(sft.feedback_id) == ['a'] and list(kto.label) == ['True', 'False', 'False']
    from lawbot.llm import build_prompt

    assert sft.prompt.iloc[0] == build_prompt(hits, '질문A') and sft.completion.iloc[0] == '【결론】\n답'
    assert set(q.split) <= {'train', 'val'}
    assert "지원하지 않는 프로필이라 뺌 1: ['v1'] (지원 범위 v4·v5)" in lines_
    assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in (tmp_path / 'out').iterdir())
    d.loc['c', 'h_gold'] = '제26조'  # gold article without a law name
    d.reset_index().to_csv(out, index=False, encoding='utf-8-sig')
    with pytest.raises(ValueError, match='법령명 제N조'):
        feedback_export.export(out, tmp_path / 'out', articles=arts)
    d.loc['c', ['h_gold', 'h_ok']] = ['', '애매']
    d.reset_index().to_csv(out, index=False, encoding='utf-8-sig')
    with pytest.raises(ValueError, match='h_ok'):
        feedback_export.export(out, tmp_path / 'out', articles=arts)


def test_export_stale_count_ignores_definition_excerpts(tmp_path):
    excerpt = '6. "평균임금"이란 지급된 임금의 평균이다.'
    definition = dict(
        law='근로기준법',
        article_id='제2조',
        title='정의',
        doc=f'근로기준법 제2조(정의)\n{excerpt}',
        definition_item='6',
    )
    unchanged = fb_row('current', '질문A')
    article = unchanged['hits'][0]
    unchanged['hits'].append(definition)
    changed = fb_row(
        'changed', '질문B', hits=[article | {'doc': article['doc'].replace('본문', '이전 본문')}, definition]
    )
    write_rows(tmp_path / 'fb', [unchanged, changed])
    review = tmp_path / 'review.csv'
    feedback_review.review([tmp_path / 'fb'], review, evals=[])
    reviewed = pd.read_csv(review, encoding='utf-8-sig').fillna('')
    reviewed['h_ok'] = '맞음'
    reviewed.to_csv(review, index=False, encoding='utf-8-sig')
    articles = tmp_path / 'articles.csv'
    pd.DataFrame(
        [
            dict(law='근로기준법', article_id='제26조', title='해고의 예고', deleted=0, text='본문'),
            dict(law='근로기준법', article_id='제2조', title='정의', deleted=0, text=f'① 정의 전문\n{excerpt}'),
        ]
    ).to_csv(articles, index=False, encoding='utf-8-sig')

    out = tmp_path / 'out'
    summary = feedback_export.export(review, out, articles=articles)
    assert '다른 기록 1건' in '\n'.join(summary)
    sft = pd.read_csv(out / 'fb_sft.csv', encoding='utf-8-sig').set_index('feedback_id')
    assert excerpt in sft.loc['current', 'prompt']


@pytest.mark.parametrize('source', ['jsonl', 'db'])
@pytest.mark.parametrize('prefix', ['=', '+', '-', '@', '\t', '\r'])
def test_export_preserves_original_formula_text(tmp_path, source, prefix):
    from lawbot.llm import build_prompt

    row = fb_row('a', prefix + '질문')
    row.update(answer_shown=prefix + '표시 답변', answer_raw=prefix + '원문 답변', system=prefix + '시스템')
    folder = tmp_path / 'source'
    write_rows(folder, [row])
    db = None
    if source == 'db':
        db = tmp_path / 'private' / 'lawbot.db'
        migrate.init(db)
        with connect(db, write=True) as conn:
            write_feedback(conn, prepare_feedback(list(folder.glob('*.jsonl'))))
    review_csv = tmp_path / 'review.csv'
    feedback_review.review([folder], review_csv, evals=[], db=db)
    reviewed = pd.read_csv(review_csv, dtype=str, keep_default_na=False, encoding='utf-8-sig')
    assert 'fmt' not in reviewed.columns
    assert reviewed.loc[0, 'question'] == "'" + row['question']
    assert reviewed.loc[0, 'answer_shown'] == "'" + row['answer_shown']
    reviewed.loc[0, ['h_ok', 'h_gold']] = ['맞음', '근로기준법 제26조']
    reviewed.to_csv(review_csv, index=False, encoding='utf-8-sig')
    feedback_export.export(review_csv, tmp_path / 'out')
    for name in ('fb_questions', 'fb_emb_pairs'):
        exported = pd.read_csv(tmp_path / 'out' / f'{name}.csv', keep_default_na=False, encoding='utf-8-sig')
        assert exported.loc[0, 'question'] == row['question']
    for name in ('fb_sft', 'fb_kto'):
        exported = pd.read_csv(tmp_path / 'out' / f'{name}.csv', keep_default_na=False, encoding='utf-8-sig')
        assert 'fmt' not in exported.columns
        assert exported.loc[0, 'system'] == row['system']
        assert exported.loc[0, 'prompt'] == build_prompt(row['hits'], row['question'])
        assert exported.loc[0, 'completion'] == row['answer_raw']


@pytest.mark.parametrize(
    'missing, null',
    [('system', 'answer_raw')]
    + [(key, None) for key in ('question', 'label', 'reason', 'hits', 'model', 'system', 'answer_raw')]
    + [(None, key) for key in ('question', 'label', 'hits', 'model', 'system', 'answer_raw')],
)
def test_export_skips_records_without_training_fields(tmp_path, capsys, missing, null):
    valid = fb_row('valid', '정상 질문')
    legacy = fb_row('legacy', '과거 질문')
    if missing is not None:
        del legacy[missing]
    if null is not None:
        legacy[null] = None
    review = tmp_path / 'review.csv'
    pd.DataFrame(
        [
            dict(feedback_id=fid, h_ok='맞음', h_gold='근로기준법 제26조', h_scope='', h_note='')
            for fid in ('legacy', 'valid')
        ]
    ).to_csv(review, index=False, encoding='utf-8-sig')
    feedback_review.companion(review).write_text(
        '\n'.join(json.dumps(r, ensure_ascii=False) for r in (legacy, valid)), encoding='utf-8'
    )

    out = tmp_path / 'out'
    feedback_export.main([str(review), '--out', str(out)])

    assert "학습 필수 필드가 없어 뺌 1: ['legacy']" in capsys.readouterr().out.splitlines()
    for name in ('fb_questions', 'fb_emb_pairs', 'fb_sft', 'fb_kto'):
        exported = pd.read_csv(out / f'{name}.csv', encoding='utf-8-sig')
        assert exported.feedback_id.tolist() == ['valid']
        if name in ('fb_sft', 'fb_kto'):
            assert exported.system.tolist() == [valid['system']]
            assert exported.completion.tolist() == [valid['answer_raw']]


def test_split_is_deterministic():
    ids = [f'id{i}' for i in range(50)]
    s = feedback_export.assign_split(ids)
    assert s == feedback_export.assign_split(list(reversed(ids))) and sum(v == 'val' for v in s.values()) == 5


# ---- With decree attachment ----
def test_decree_turn_record(env, tmp_path):
    """T11: hits of an attachment model (Pro) turn keep decree kind and parent_law, and attachment settings, counts and measurements are recorded."""
    import test_decree as td

    env.setattr(td.RR, 'SCORES', {})
    env.setattr(td.RR, 'ERROR', None)
    env.setattr(td.RR, 'model', 'test-reranker', raising=False)
    a = td.make()
    fb = feedback.Feedback(tmp_path)
    q = '해고 예고?'
    tid, _ = turn(a, fb, question=q)
    _, hits, _, st = list(service.ask(a, q))[-1]
    assert len(hits) > 3 and st['n_decree'] == len(hits) - 3
    row = fb.save('s1', tid, 'like')
    assert row['hits'] == json.loads(json.dumps(hits, default=feedback.jsonable, ensure_ascii=False))
    assert row['rerank_model'] == a.reranker.model
    assert [x.get('kind') for x in row['hits'][3:]] and all(
        x['kind'] in ('시행령', '시행규칙') for x in row['hits'][3:]
    )
    assert all('kind' not in x for x in row['hits'][:3]) and row['hits'][3]['parent_law']
    assert row['decree'] == {'tau': 0.9, 'k': 2} and row['n_decree'] == st['n_decree']
    assert row['timing']['decree_rerank'] is not None
    tid, _ = turn(td.make(None), fb, question=q)
    row = fb.save('s1', tid, 'like')
    assert row['decree'] is None and row['n_decree'] is None and len(row['hits']) == 3


def test_export_with_decree_hits(env, tmp_path):
    """T12: records with decree hits: no article mismatch warning, a decree block in the prompt, and decree articles in h_gold."""
    hits = [
        {
            'law': '근로기준법',
            'article_id': '제26조',
            'title': '해고의 예고',
            'score': 0.9,
            'doc': '근로기준법 제26조(해고의 예고)\n본문26',
        },
        {
            'law': '근로기준법 시행령',
            'article_id': '제2조',
            'title': '평균임금의 계산',
            'score': 0.7,
            'doc': '근로기준법 시행령 제2조(평균임금의 계산)\n본문시2',
            'kind': '시행령',
            'parent_law': '근로기준법',
        },
    ]
    write_rows(tmp_path / 'fb', [fb_row('a', '질문A', hits=hits)])
    out = tmp_path / 'review.csv'
    feedback_review.review([tmp_path / 'fb'], out, evals=[])
    d = pd.read_csv(out, dtype=str, keep_default_na=False, encoding='utf-8-sig')
    assert d.loc[0, 'hits'] == '근로기준법 제26조; 근로기준법 시행령 제2조'
    d.loc[0, ['h_ok', 'h_gold']] = ['맞음', '근로기준법 시행령 제2조']
    d.to_csv(out, index=False, encoding='utf-8-sig')
    law = tmp_path / 'law.csv'
    pd.DataFrame(
        {
            'law': ['근로기준법'],
            'article_id': ['근로기준법 제26조'],
            'article_no': ['제26조'],
            'title': ['해고의 예고'],
            'deleted': 0,
            'text': ['본문26'],
        }
    ).to_csv(law, index=False, encoding='utf-8-sig')
    dec = tmp_path / 'dec.csv'
    pd.DataFrame(
        {
            'law': ['근로기준법', '근로기준법 시행령'],
            'article_id': ['근로기준법 제26조', '근로기준법 시행령 제2조'],
            'article_no': ['제26조', '제2조'],
            'title': ['해고의 예고', '평균임금의 계산'],
            'deleted': 0,
            'text': ['본문26', '본문시2'],
            'kind': ['법률', '시행령'],
        }
    ).to_csv(dec, index=False, encoding='utf-8-sig')
    text = '\n'.join(feedback_export.export(out, tmp_path / 'out', articles=[law, dec]))
    assert '다른 기록' not in text
    read = lambda n: pd.read_csv(tmp_path / 'out' / f'{n}.csv', dtype=str, keep_default_na=False, encoding='utf-8-sig')
    from lawbot.llm import build_prompt

    sft, pairs = read('fb_sft'), read('fb_emb_pairs')
    assert sft.prompt.iloc[0] == build_prompt(hits, '질문A') and '[2] 근로기준법 시행령 제2조' in sft.prompt.iloc[0]
    assert list(pairs.gold) == ['근로기준법 시행령 제2조'] and pairs.positive.iloc[0] == hits[1]['doc']
    with pytest.raises(ValueError, match='조문 CSV에 없음'):  # law CSV only: decree gold articles cannot be found
        feedback_export.export(out, tmp_path / 'out2', articles=law)
    d.loc[0, 'h_gold'] = ''
    d.to_csv(out, index=False, encoding='utf-8-sig')
    assert '다른 기록 1' in '\n'.join(
        feedback_export.export(out, tmp_path / 'out2', articles=law)
    )  # decree hits cannot be matched


def test_export_default_articles_include_decrees():
    from lawbot.paths import V4_ARTICLES, V4_DECREE_ARTICLES

    assert feedback_export.ARTICLES == (V4_ARTICLES, V4_DECREE_ARTICLES)
    docs = feedback_export.article_docs(feedback_export.ARTICLES)
    assert ('근로기준법', '제26조') in docs and ('근로기준법 시행령', '제2조') in docs


@pytest.mark.parametrize('include_v4', [True, False], ids=['mixed', 'v5-only'])
def test_export_cli_accepts_v5_gold_and_counts_unsupported_profiles(tmp_path, capsys, include_v4):
    tax_key = ('소득세법 시행령', '제38조')
    tax_doc = feedback_export.article_docs(ROOT / 'data/v5/law_articles_v5_decree.csv')[tax_key]
    entries = [
        (fb_row('v5', '질문B', profile='v5'), ' '.join(tax_key)),
        (fb_row('legacy', '질문C', profile='v1'), '알 수 없는 조문'),
    ]
    if include_v4:
        entries.insert(0, (fb_row('v4', '질문A'), '근로기준법 제26조'))
    write_rows(tmp_path / 'fb', [record for record, _ in entries])
    review = tmp_path / 'review.csv'
    feedback_review.review([tmp_path / 'fb'], review, evals=[])
    d = pd.read_csv(review, encoding='utf-8-sig', keep_default_na=False)
    d['h_ok'] = '맞음'
    d['h_gold'] = [gold for _, gold in entries]
    d.to_csv(review, index=False, encoding='utf-8-sig')

    out = tmp_path / 'out'
    feedback_export.main([str(review), '--out', str(out)])
    summary = capsys.readouterr().out
    assert "지원하지 않는 프로필이라 뺌 1: ['legacy'] (지원 범위 v4·v5)" in summary.splitlines()
    pairs = pd.read_csv(out / 'fb_emb_pairs.csv', encoding='utf-8-sig').set_index('feedback_id')
    expected_ids = ['v4', 'v5'] if include_v4 else ['v5']
    assert list(pairs.index) == expected_ids
    assert pairs.loc['v5', 'positive'] == tax_doc
    for name in ('fb_questions', 'fb_sft', 'fb_kto'):
        assert list(pd.read_csv(out / f'{name}.csv', encoding='utf-8-sig').feedback_id) == expected_ids


def test_export_uses_configured_corpus_of_each_record(env, tmp_path):
    gold = '근로기준법 제26조'
    hits = {}
    for profile in ('v4', 'v5'):
        csv = tmp_path / f'{profile}.csv'
        pd.DataFrame(
            [dict(law='근로기준법', article_id='제26조', title='해고의 예고', deleted=0, text=f'{profile} 본문')]
        ).to_csv(csv, index=False, encoding='utf-8-sig')
        env.setenv(f'LAWBOT_{profile.upper()}_ARTICLES', str(csv))
        env.setenv(f'LAWBOT_{profile.upper()}_DECREE_ARTICLES', str(csv))
        hits[profile] = [
            dict(
                law='근로기준법',
                article_id='제26조',
                title='해고의 예고',
                score=0.9,
                doc=f'{gold}(해고의 예고)\n{profile} 본문',
            )
        ]
    write_rows(tmp_path / 'fb', [fb_row(p, f'{p} 질문', profile=p, hits=hs) for p, hs in hits.items()])
    review = tmp_path / 'review.csv'
    feedback_review.review([tmp_path / 'fb'], review, evals=[])
    d = pd.read_csv(review, encoding='utf-8-sig', keep_default_na=False)
    d['h_gold'] = gold
    d.to_csv(review, index=False, encoding='utf-8-sig')

    out = tmp_path / 'out'
    summary = '\n'.join(feedback_export.export(review, out))
    assert '다른 기록' not in summary
    pairs = pd.read_csv(out / 'fb_emb_pairs.csv', encoding='utf-8-sig').set_index('feedback_id')
    assert pairs.positive.to_dict() == {p: hs[0]['doc'] for p, hs in hits.items()}
