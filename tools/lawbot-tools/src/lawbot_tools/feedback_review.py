"""Build a review CSV: ``uv run python -m lawbot_tools.feedback_review <feedback folder or file>... [--out review.csv] [--keep previous.csv]``.

Build a human review CSV from SQLite feedback or legacy JSONL records.
1. Keep only the last row per turn_id and drop 'cleared' (deselected) rows.
2. Compare with eval questions after lowercasing and removing non-word characters and underscores.
   Drop exact matches and scores at or above the similarity threshold (default 0.9).
   Exclude val overlaps because val guides tuning and selection of models trained on feedback.
   Report IDs without printing question text.
3. Write the review CSV (utf-8-sig for Excel and Numbers) and the .jsonl of the same name (the full records
   the export reads), both with permission 600.
   Escape formula-leading external text only in the review CSV; the JSONL retains training originals.
   Columns for people to fill: h_ok (맞음/틀림/모름), h_gold (gold articles '법령명 제N조', several separated
   by ;), h_scope (범위 안/범위 밖), h_note.
The output files contain question text: inside the repo only .gitignore'd paths are allowed (feedback_review_*
is gitignored).
"""

import argparse
import datetime
import json
import os
from pathlib import Path

import pandas as pd

from lawbot.db.migrate import startup_path
from lawbot.feedback import check_private
from lawbot.feedback_store import read_records
from lawbot.paths import DATA, EVAL, V4_QA, V4_SPLIT
from lawbot.qa_rules import LEAK_SPLITS, THRESHOLD, Overlap, protected_split
from lawbot.qa_rules import latest_rows as latest
from lawbot.qa_rules import norm as norm

DECREE_QA, DECREE_SPLIT = (
    DATA / 'decree_exp' / 'qa_decree_v4.csv',
    DATA / 'decree_exp' / 'split_decree_v4.csv',
)  # decree questions (same file as eval_v4.DQ_QA)

E = dict(encoding='utf-8-sig')
HUMAN = ('h_ok', 'h_gold', 'h_scope', 'h_note')
COLUMNS = (
    'feedback_id',
    'turn_id',
    'ts',
    'label',
    'reason',
    'model',
    'refused',
    'question',
    'hits',
    'answer_shown',
    *HUMAN,
)
SHOW_IDS = 30  # print at most this many excluded question ids


def _split_questions(source, qa_path, split_path, splits=LEAK_SPLITS, *, categories=None):
    qa, split_rows = pd.read_csv(qa_path, **E), pd.read_csv(split_path, **E)
    joined = qa.merge(split_rows[['id', 'split_emb', 'split_sllm']], on='id', validate='one_to_one')
    if categories is not None:
        joined = joined[joined.eval_cat.isin(categories)]
    joined = joined.assign(
        protected=[
            protected_split(emb, sllm)
            for emb, sllm in joined[['split_emb', 'split_sllm']].itertuples(index=False, name=None)
        ]
    )
    return [
        (f'{source}_{split}', question_id, question)
        for split in splits
        for question_id, question in joined.loc[joined.protected == split, ['id', 'question']].itertuples(
            index=False, name=None
        )
    ]


def eval_sets():
    """Return source, ID, and question for protected evaluation records."""
    out = _split_questions('v4', V4_QA, V4_SPLIT, LEAK_SPLITS[::-1], categories=('A_lsa', 'B_newlaw'))
    out += _split_questions('decree', DECREE_QA, DECREE_SPLIT)
    for name, path in (
        ('oos', DATA / 'oos_eval.csv'),
        ('scope', DATA / 'scope_controls.csv'),
        ('refusal_hard', DATA / 'refusal_hard_cases.csv'),
        ('labor_eval', EVAL),
    ):
        d = pd.read_csv(path, **E)
        out += [(name, i, q) for i, q in zip(d['id'], d['question'])]
    v5 = DATA / 'v5'
    out += _split_questions('v5', v5 / 'qa_tax_v5.csv', v5 / 'split_tax_v5.csv')
    reasoning = pd.read_csv(v5 / 'qa_reasoning_val.csv', **E)
    out += [('reasoning_v5_2', i, q) for i, q in zip(reasoning['id'], reasoning['question'])]
    return out


def files(paths):
    """feedback_*.jsonl for a folder (by name), the file itself otherwise."""
    out = []
    for p in map(Path, paths):
        p = p.expanduser()
        if p.is_dir():
            out += sorted(p.glob('feedback_*.jsonl'))
        elif p.is_file():
            out.append(p)
        else:
            raise FileNotFoundError(f'피드백 폴더·파일이 없습니다: {p}')
    return out


def load(paths):
    """Return (records, number of broken lines). Skips lines such as a last line cut off while writing."""
    rows, bad = [], 0
    for f in files(paths):
        for line in f.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                bad += 1
    return rows, bad


def hit_keys(r):
    return '; '.join(f'{h.get("law") + " " if h.get("law") else ""}{h["article_id"]}' for h in r.get('hits') or [])


def _csv_text(value):
    """Keep spreadsheet formulas inert without changing the source record."""
    return "'" + value if isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r')) else value


def review_frame(rows, keep=None):
    """Review CSV table. ``keep``: the previous review CSV (columns filled by people carry over by feedback_id)."""
    prev = {}
    if keep is not None:
        k = pd.read_csv(keep, dtype=str, keep_default_na=False, **E)
        prev = {r['feedback_id']: r for _, r in k.iterrows()}
    out = []
    for r in rows:
        p = prev.get(r['feedback_id'], {})
        out.append(
            {
                c: _csv_text(r.get(c)) if c in ('reason', 'model', 'question', 'answer_shown') else r.get(c)
                for c in COLUMNS
                if c not in HUMAN and c != 'hits'
            }
            | {'hits': _csv_text(hit_keys(r))}
            | {h: p.get(h, '') for h in HUMAN}
        )
    return pd.DataFrame(out, columns=list(COLUMNS))


def private_write(path, text):
    """Write anew with permission 600."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
        f.write(text)
    os.chmod(path, 0o600)


def companion(csv_path):
    """Full-record JSONL with the same name as the review CSV."""
    return Path(csv_path).with_suffix('.jsonl')


def review(paths, out, keep=None, threshold=THRESHOLD, evals=None, *, db=None):
    """Write ``out`` (CSV) and ``companion(out)`` (JSONL) and return the summary lines."""
    out = Path(out)
    check_private(out, 'feedback_review 출력', folder=False)
    check_private(companion(out), 'feedback_review 출력', folder=False)
    rows, bad = (read_records(db), 0) if db is not None else load(paths)
    kept, cleared = latest(rows)
    ov = Overlap(eval_sets() if evals is None else evals, threshold)
    final, dropped = [], []
    for r in kept:
        m = ov.match(r.get('question', ''))
        if m:
            dropped.append((r['feedback_id'], *m))
        else:
            final.append(r)
    out.parent.mkdir(parents=True, exist_ok=True)
    private_write(out, '﻿' + review_frame(final, keep).to_csv(index=False))
    private_write(companion(out), ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in final))
    lines = [
        f'읽은 줄 {len(rows)} (깨진 줄 {bad}) · 답변 {len(kept) + cleared}개 · 선택 해제로 뺌 {cleared}',
        f'평가 데이터와 겹쳐 뺌 {len(dropped)} (완전 일치 {sum(d[2] == "exact" for d in dropped)}, '
        f'유사도 {threshold} 이상 {sum(d[2] != "exact" for d in dropped)})',
    ]
    lines += [f'  {fid} ↔ {key} ({how})' for fid, key, how in dropped[:SHOW_IDS]]
    if len(dropped) > SHOW_IDS:
        lines.append(f'  … 외 {len(dropped) - SHOW_IDS}건')
    d = pd.DataFrame(final, columns=['label', 'reason'])
    lines.append(
        f'검수 대상 {len(final)} · like {int((d.label == "like").sum())} · flag {int((d.label == "flag").sum())}'
        + ''.join(f' · {k} {v}' for k, v in d.loc[d.label == 'flag', 'reason'].value_counts().items())
    )
    lines.append(f'→ {out} (+ {companion(out).name})')
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description='피드백 DB 또는 JSONL → 검수 CSV (평가 데이터와 겹치는 질문 제외)')
    ap.add_argument('paths', nargs='*', help='피드백 폴더(feedback_*.jsonl) 또는 파일. 여러 개면 함께 읽음')
    ap.add_argument('--db', help='피드백 DB 경로 (상대 경로는 레포 최상위 기준)')
    ap.add_argument('--out', default=f'feedback_review_{datetime.date.today():%Y-%m-%d}.csv')
    ap.add_argument('--keep', help='이전 검수 CSV: 같은 feedback_id의 h_* 열을 이어받음')
    ap.add_argument('--threshold', type=float, default=THRESHOLD, help='difflib 유사도 기준 (이상이면 뺌)')
    a = ap.parse_args(argv)
    if bool(a.paths) == bool(a.db):
        ap.error('피드백 폴더·파일 또는 --db 중 하나를 지정하세요.')
    try:
        db = startup_path(a.db) if a.db else None
    except RuntimeError as exc:
        ap.exit(2, f'feedback_review: {exc}\n')
    for line in review(a.paths, a.out, a.keep, a.threshold, db=db):
        print(line)


if __name__ == '__main__':
    main()
