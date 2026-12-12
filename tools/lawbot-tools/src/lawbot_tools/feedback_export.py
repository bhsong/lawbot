"""Export reviewed feedback: ``uv run python -m lawbot_tools.feedback_export <review CSV> --out data/feedback/``.

A review CSV filled in by people (lawbot_tools.feedback_review) plus the .jsonl of the same name (full records)
-> training and development CSVs:
- fb_questions.csv: every reviewed question (rows with h_ok or h_gold); questions for a new dev set
- fb_emb_pairs.csv: (question, gold article) positives from rows with h_gold; with reason=retrieval, the top
  retrieved article at the time becomes a hard negative
- fb_sft.csv: h_ok=맞음 and label=like (system, prompt, raw answer)
- fb_kto.csv: rows where h_ok is 맞음 or 틀림, labeled good (True) or bad (False) (unpaired labels as in TRL's
  KTOTrainer)
Prompts are rebuilt from the saved hits with llm.build_prompt (no model needed). Split: val is held out from
the feedback with random_state=42 (split column). Evaluation still uses only the existing test set; feedback
never goes into test. The output contains question text: inside the repo only .gitignore'd folders are allowed
(data/feedback/ is gitignored). File permission 600.
"""

import argparse
import json
from pathlib import Path

import pandas as pd

from lawbot import citation, deploy
from lawbot.feedback import check_private
from lawbot.paths import V4_ARTICLES, V4_DECREE_ARTICLES
from lawbot.qa_rules import OK_TO_VERDICT
from lawbot_tools.feedback_review import E, companion, private_write

SEED = 42
ARTICLES = (V4_ARTICLES, V4_DECREE_ARTICLES)  # Explicit v4 corpus for existing callers.
SUPPORTED_PROFILES = ('v4', 'v5')
VAL_FRAC = 0.1
SCOPE_VALUES = ('범위 안', '범위 밖')


def read_review(path):
    """Return (review table, feedback_id -> full record). Invalid cells raise ValueError with the row number."""
    d = pd.read_csv(path, dtype=str, keep_default_na=False, **E)
    for c in ('feedback_id', 'h_ok', 'h_gold', 'h_scope', 'h_note'):
        if c not in d:
            raise ValueError(f'{path}: 열 없음 {c}')
    d = d.map(str.strip)
    errs = [f'{i + 2}행 h_ok {v!r} (맞음/틀림/모름)' for i, v in d['h_ok'].items() if v and v not in OK_TO_VERDICT]
    errs += [
        f'{i + 2}행 h_scope {v!r} (범위 안/범위 밖)' for i, v in d['h_scope'].items() if v and v not in SCOPE_VALUES
    ]
    if errs:
        raise ValueError(f'{path}: ' + '; '.join(errs[:10]))
    side = companion(path)
    if not side.is_file():
        raise FileNotFoundError(f'검수 CSV와 같은 이름의 전체 기록이 없습니다: {side} (feedback_review가 함께 씀)')
    records = {r['feedback_id']: r for r in map(json.loads, side.read_text(encoding='utf-8').splitlines()) if r}
    missing = [f for f in d['feedback_id'] if f not in records]
    if missing:
        raise ValueError(f'{side}에 없는 feedback_id: {missing[:5]}')
    return d, records


def parse_gold(value, keys):
    """'근로기준법 제26조; 최저임금법 제6조' -> [('근로기준법', '제26조'), …]. Missing law names or unknown articles raise ValueError."""
    out = []
    for item in filter(None, (s.strip() for s in value.split(';'))):
        cites = citation.parse(item)
        if len(cites) != 1 or cites[0][0] is None:
            raise ValueError(f"h_gold는 '법령명 제N조' 형식: {item!r}")
        if keys is not None and cites[0] not in keys:
            raise ValueError(f'h_gold의 조문이 조문 CSV에 없음: {item!r}')
        out.append(cites[0])
    return out


def article_docs(articles):
    """{(law, '제N조'): search document string} (same string as retriever.doc_text, deleted articles excluded).

    ``articles``: one or more article CSVs, merged from the first (decree law names such as '근로기준법 시행령'
    never collide with law keys).
    """
    if isinstance(articles, (list, tuple)):
        return {k: v for a in articles for k, v in article_docs(a).items()}
    from lawbot.retriever import doc_text

    law = pd.read_csv(articles, **E)
    law = law[law['deleted'] == 0].reset_index(drop=True)
    if 'article_no' in law:
        law['article_id'] = law['article_no']
    return dict(zip(zip(law['law'], law['article_id']), doc_text(law)))


def assign_split(ids, frac=VAL_FRAC):
    """feedback_id → 'train'/'val' (random_state=42)"""
    s = pd.Series(sorted(ids), dtype=str)
    val = set(s.sample(frac=frac, random_state=SEED)) if len(s) else set()
    return {i: 'val' if i in val else 'train' for i in s}


def export(review_csv, out, articles=None, frac=VAL_FRAC):
    """Write four CSVs using each record's corpus, or the explicit CSV override."""
    from lawbot.llm import build_prompt

    out = Path(out)
    check_private(out, '--out')
    d, records = read_review(review_csv)
    d = d[(d['h_ok'] != '') | (d['h_gold'] != '')]
    skipped = [f for f in d['feedback_id'] if records[f].get('profile') not in SUPPORTED_PROFILES]
    d = d[~d['feedback_id'].isin(skipped)]
    required = ('question', 'label', 'reason', 'hits', 'model', 'system', 'answer_raw')
    incomplete = [
        f
        for f in d['feedback_id']
        if any(key not in records[f] or (records[f][key] is None and key != 'reason') for key in required)
    ]
    d = d[~d['feedback_id'].isin(incomplete)]
    profiles = sorted({records[f]['profile'] for f in d['feedback_id']})
    override = article_docs(articles) if articles is not None else None
    docs_by_profile = {p: override if override is not None else article_docs(deploy.article_paths(p)) for p in profiles}
    golds = {
        f: parse_gold(g, docs_by_profile[records[f]['profile']]) for f, g in zip(d['feedback_id'], d['h_gold'])
    }  # stop before writing when any cell is invalid
    split = assign_split(d['feedback_id'], frac)
    stale = 0
    qs, pairs, sft, kto = [], [], [], []
    for _, row in d.iterrows():
        f = row['feedback_id']
        r, sp = records[f], split[f]
        docs = docs_by_profile[r['profile']]
        hits = r['hits']
        stale += any(docs.get((h.get('law'), h['article_id'])) != h['doc'] for h in hits if 'definition_item' not in h)
        qs.append(
            {'feedback_id': f, 'split': sp, 'question': r['question'], 'label': r['label'], 'reason': r['reason']}
            | {c: row[c] for c in ('h_ok', 'h_gold', 'h_scope', 'h_note')}
        )
        gold = golds[f]
        if gold:
            top = hits[0] if hits and r.get('reason') == 'retrieval' else None
            neg = top['doc'] if top and (top.get('law'), top['article_id']) not in gold else ''
            pairs += [
                {
                    'feedback_id': f,
                    'split': sp,
                    'question': r['question'],
                    'positive': docs[g],
                    'negative': neg,
                    'gold': citation.key(*g),
                }
                for g in gold
            ]
        verdict = OK_TO_VERDICT.get(row['h_ok'])
        if verdict in ('correct', 'incorrect'):
            ex = {
                'feedback_id': f,
                'split': sp,
                'model': r['model'],
                'system': r['system'],
                'prompt': build_prompt(hits, r['question']),
                'completion': r['answer_raw'],
            }
            kto.append(ex | {'label': verdict == 'correct'})
            if verdict == 'correct' and r['label'] == 'like':
                sft.append(ex)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in (('fb_questions', qs), ('fb_emb_pairs', pairs), ('fb_sft', sft), ('fb_kto', kto)):
        private_write(out / f'{name}.csv', '﻿' + pd.DataFrame(rows).to_csv(index=False))
    lines = [
        f'검수한 질문 {len(qs)} (val {sum(s == "val" for s in split.values())}) · 임베딩 쌍 {len(pairs)} '
        f'(hard negative {sum(bool(p["negative"]) for p in pairs)}) · SFT {len(sft)} · KTO {len(kto)} → {out}'
    ]
    if skipped:
        supported = '·'.join(SUPPORTED_PROFILES)
        lines.append(f'지원하지 않는 프로필이라 뺌 {len(skipped)}: {skipped[:5]} (지원 범위 {supported})')
    if incomplete:
        lines.append(f'학습 필수 필드가 없어 뺌 {len(incomplete)}: {incomplete[:5]}')
    no_gold = [f for f, g in golds.items() if not g and records[f].get('reason') == 'retrieval']
    if no_gold:  # a retrieval error becomes an embedding pair only with a gold article
        lines.append(f'⚠ 검색 오류인데 h_gold가 빈 행 {len(no_gold)}: {no_gold[:5]}')
    if stale:
        lines.append(
            f'⚠ 저장한 참고 조문이 지금 조문 CSV와 다른 기록 {stale}건 (법령 데이터가 바뀜: dataset_version 확인)'
        )
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description='검수 CSV → 학습·개발용 CSV (fb_questions·fb_emb_pairs·fb_sft·fb_kto)')
    ap.add_argument('review', help='사람이 채운 feedback_review_<날짜>.csv (같은 이름의 .jsonl이 옆에 있어야 함)')
    ap.add_argument('--out', default='data/feedback/')
    ap.add_argument(
        '--articles',
        nargs='+',
        help='정답 조문·참고 조문 본문을 찾을 조문 CSV (기본: 기록의 v4·v5 프로필별 법률·하위법령 CSV)',
    )
    ap.add_argument('--val-frac', type=float, default=VAL_FRAC)
    a = ap.parse_args(argv)
    for line in export(a.review, a.out, a.articles, a.val_frac):
        print(line)


if __name__ == '__main__':
    main()
