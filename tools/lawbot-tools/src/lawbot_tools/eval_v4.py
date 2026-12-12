"""Re-evaluate the v4 web app configuration (.env as is: v4 retrieval over 415 articles + reranker + answer model).

    uv run lawbot-eval-v4            (all: retrieval -> answers -> oos -> refusal -> summary)
    uv run lawbot-eval-v4 <stage> [--tag NAME] [--n 200] [--split test|val]
    uv run lawbot-eval-v4 compare --base <tag> --new <tag>

macOS only; needs the models.

- retrieval: the whole split (test 2,075 / val 1,110). Embedding rank (among 415 articles) and rerank rank
  (among 10 candidates) -> Recall@1/3/10, MRR
- answers: a fixed-seed sample split evenly between A_lsa and B_newlaw (--n), answered through the same
  service.ask as the web app and scored. A_lsa test 650 (the same questions as labor_eval_keywords) gets
  keyword scoring; the rest (B_newlaw, val) only citation and refusal scoring
- oos: 102 out-of-scope questions. Questions sourced from the 7 laws are reclassified as in scope (must answer
  and cite that law), plus 20 in-scope controls (scope_controls). Evaluation-only, so never run with --split val
- refusal: 100 questions from the answers sample get 3 context articles without the gold (other-law articles or
  similar articles) to check that the model refuses
- decree: only for configurations with decree attachment on (LAWBOT_DECREE_ENABLED=1 for that model), --split
  val only. (1) 444 decree-gold val questions (data/decree_exp/qa_decree_v4.csv + split_decree_v4.csv): gold
  decree candidate and attachment coverage. (2) a fixed sample of 200 of them (ids in
  data/v4/decree_ctx_dq_val200.csv) answered through service.ask and scored on decree citation and refusal.
  With decrees on, retrieval adds the other-law decree attachment ratio, answers add the attached decrees
  (decrees column), and the default tag gets a _dec suffix (e.g. pro_rr_dec_val) so columns never mix with
  existing tag files
- summary: metric table from the result files -> results/v4/summary_<tag>.csv, failure types ->
  results/v4/fail_<tag>.csv
- compare: put the summaries and failure types of two tags side by side and warn about metrics that got worse
  by the report.py thresholds

Results are written one row per question to results/v4/<stage>_<tag>.csv as they finish; after an interruption
the same command resumes. Record generation and retrieval server model metadata separately for every run.
Test questions are for evaluation only: settings, prompts and rules are chosen from --split val results.
"""

import argparse
import concurrent.futures
import datetime
import json
import os
import re
import subprocess
import sys
import time

import numpy as np
import pandas as pd

from lawbot import deploy, envfile, manifest, service

# citation and refusal checks use the same citation module as the web app (existing names such as ev.citations, ev.refused and ev.key are kept)
from lawbot.citation import LAW_ALIASES, NONEXISTENT, OUTSIDE, WRONG_LAW, check, citations, cite_section, refused  # noqa: F401 (keeps existing names such as ev.LAW_ALIASES; checked by test_citation)
from lawbot.citation import hit_key as key
from lawbot.decree import is_decree
from lawbot.paths import DATA, EVAL, RESULTS, ROOT, V4_QA, V4_SPLIT
from lawbot_common.model_use import keep_models_in_use
from lawbot_tools.score_answers import score_one

OUT = RESULTS / 'v4'
SEED = 42
E = dict(encoding='utf-8-sig')

# oos_eval.csv source -> law within the v4 scope (other sources remain out of scope)
OOS_IN_SCOPE = {
    '남녀고용평등법': '남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률',
    '최저임금법': '최저임금법',
    '근로자퇴직급여 보장법': '근로자퇴직급여 보장법',
    '기간제법': '기간제 및 단시간근로자 보호 등에 관한 법률',
    '임금채권보장법': '임금채권보장법',
    '파견법': '파견근로자 보호 등에 관한 법률',
}
# 2026-04-07 Labor Standards Act amendment: penalties for unpaid wages etc. moved from Article 109 (3 years, 30 million KRW) to Article 107 (5 years, 50 million KRW)
# v4 gold articles (qa_full_v4) follow the amended act; only questions whose keywords state the old penalty are switched to the new one (the evaluation file is unchanged)
KEYWORD_FIX = {'Q2443': '[["5년이하"], ["5천만원", "5000만원"]]', 'Q2453': '[["5년이하"], ["5천만원", "5000만원"]]'}


def cite_gold(answer, gold):
    """``gold``: '근로기준법 제26조'. Cited with the correct law name and not a refusal."""
    law, no = gold.rsplit(' ', 1)
    return (law, no) in citations(answer) and not refused(answer)


SPLITS = ('test', 'val')

DQ_QA, DQ_SPLIT = DATA / 'decree_exp' / 'qa_decree_v4.csv', DATA / 'decree_exp' / 'split_decree_v4.csv'
# decree answer sample of 200 (same ids as the eval_decree experiment)
DQ_SAMPLE = DATA / 'v4' / 'decree_ctx_dq_val200.csv'

# ---- v5: labor + tax and insurance (--dataset v5); v4 questions, samples and scoring are unchanged ----
DATASET = 'v4'  # set by main from --dataset
V5 = DATA / 'v5'
TAX_QA, TAX_SPLIT, TAX_KEYS = V5 / 'qa_tax_v5.csv', V5 / 'split_tax_v5.csv', V5 / 'answer_key_tax_v5.csv'
TAX_TOKENS = V5 / 'doc_tokens_v5.csv'  # per-article token counts (lawbot-max-seq --counts): gold-article length buckets
OOS_SOURCE_V5 = {
    'OOS073': '조세특례제한법'
}  # out-of-scope questions moved into scope in v5 (user decision on 2026-11-04; OOS074 stays)
LENGTH_BINS = ((1000, '1,000토큰 이하'), (2304, '1,000~2,304토큰'), (float('inf'), '2,304토큰 초과'))


def gold_is_decree(article_id):
    """Whether a gold article such as '소득세법 시행령 제12조' is a decree (supplementary special cases like '국민연금법 부칙<…>제4조' are laws)."""
    return article_id.rsplit(' ', 1)[0].endswith((' 시행령', ' 시행규칙'))


def load_tax(split):
    """Tax and insurance questions (D_tax) whose split_emb is ``split`` (gold may be a law or a decree)."""
    qa, sp = pd.read_csv(TAX_QA, **E), pd.read_csv(TAX_SPLIT, **E)
    t = qa.merge(sp[['id', 'split_emb']], on='id', validate='one_to_one')
    return t[t.split_emb == split].reset_index(drop=True)


def load_decree_questions(split='val', dataset='v4'):
    """Questions whose gold is a decree, with split_emb == ``split`` (444 in val). v5 adds D_tax questions whose gold is a decree or rule."""
    qa, sp = pd.read_csv(DQ_QA, **E), pd.read_csv(DQ_SPLIT, **E)
    t = qa.merge(sp[['id', 'split_emb']], on='id', validate='one_to_one')
    t = t[t.split_emb == split].reset_index(drop=True)
    if dataset == 'v5':
        tax = load_tax(split)
        t = pd.concat([t, tax.loc[tax['article_id'].map(gold_is_decree), t.columns]], ignore_index=True)
    return t


def load_test(split='test', dataset='v4'):
    """A_lsa and B_newlaw questions with split_emb == ``split`` (test 2,075 / val 1,110). v5 adds D_tax questions whose gold is a law (supplementary special cases included)."""
    qa, sp = pd.read_csv(V4_QA, **E), pd.read_csv(V4_SPLIT, **E)
    t = qa.merge(sp[['id', 'split_emb']], on='id', validate='one_to_one')
    t = t[(t.split_emb == split) & t.eval_cat.isin(['A_lsa', 'B_newlaw'])].reset_index(drop=True)
    if dataset == 'v5':
        tax = load_tax(split)
        t = pd.concat([t, tax.loc[~tax['article_id'].map(gold_is_decree), t.columns]], ignore_index=True)
    return t


def answer_sample(test, n, n_tax=0):
    """n//2 each from A_lsa and B_newlaw plus n_tax from D_tax (fixed seed), in id order. The v4 sample is the same regardless of D_tax."""
    base = test[test.eval_cat.isin(['A_lsa', 'B_newlaw'])]
    parts = [g.sample(min(n // 2, len(g)), random_state=SEED) for _, g in base.groupby('eval_cat')]
    tax = test[test.eval_cat == 'D_tax']
    if n_tax and len(tax):
        parts.append(tax.sample(min(n_tax, len(tax)), random_state=SEED))
    return pd.concat(parts).sort_values('id').reset_index(drop=True)


def keywords(dataset='v4'):
    """Keyword scoring criteria (id -> must_include, ...). v4: 650 Labor Standards Act test questions; v5 adds all of D_tax (keywords of the answer key)."""
    ev = pd.read_csv(EVAL, dtype=str, **E).set_index('id')
    for i, v in KEYWORD_FIX.items():
        ev.loc[i, 'must_include'] = v
    if dataset == 'v5':
        qa = pd.read_csv(TAX_QA, dtype=str, **E)
        keys = pd.read_csv(TAX_KEYS, dtype=str, **E)[
            ['answer_key', 'must_include', 'must_not_include', 'must_not_in_conclusion']
        ]
        tax = qa[['id', 'article_id', 'confusable_with', 'answer_key']].merge(
            keys, on='answer_key', validate='many_to_one'
        )
        ev = pd.concat([ev, tax.drop(columns='answer_key').set_index('id')])
    return ev


def cited_text(answer):
    return '|'.join(f'{l} {a}' if l else a for l, a in citations(answer))


KW_CATS = ('A_lsa', 'D_tax')  # evaluation categories with keyword scoring criteria
KW_COLS = ('group_score', 'must_not_ok', 'total_v4', 'missing_groups', 'must_not_hits')


def score_answer(qid, cat, gold, raw, kw):
    """Scoring columns of answers (shared by generation and summary rescoring).

    Keyword columns have values only for A_lsa with keyword criteria (test 650) and D_tax (answer key); the rest
    (B_newlaw, val A_lsa) are empty, so resumed files always keep the same columns.
    """
    s = score_a(kw.loc[qid].to_dict() | {'gold': gold}, raw) if cat in KW_CATS and qid in kw.index else {}
    return {
        'refusal': refused(raw),
        'cite_v4': int(cite_gold(raw, gold)),
        'cited': cited_text(raw),
        'answer_len': len(raw),
    } | {k: s.get(k) for k in KW_COLS}


def scope_map():
    """oos source -> in-scope law (v5 also includes the laws moved by OOS_SOURCE_V5)."""
    return OOS_IN_SCOPE | ({v: v for v in OOS_SOURCE_V5.values()} if DATASET == 'v5' else {})


def oos_items():
    """[(id, question, 'oos' or 'control', category, source)]. In v5 the source of OOS_SOURCE_V5 questions becomes that law."""
    oos = pd.read_csv(DATA / 'oos_eval.csv', **E)
    ctrl = pd.read_csv(DATA / 'scope_controls.csv', **E)
    moved = OOS_SOURCE_V5 if DATASET == 'v5' else {}
    items = [(r.id, r.question, 'oos', r.category, moved.get(r.id, r.source)) for r in oos.itertuples()]
    return items + [(r.id, r.question, 'control', 'control', f'근로기준법 {r.article_id}') for r in ctrl.itertuples()]


def oos_scope(kind, source):
    return 'in_control' if kind == 'control' else ('in_reclassified' if source in scope_map() else 'out')


def score_oos(scope, source, raw):
    """oos scoring columns. ``source``: oos_eval's source for out-of-scope questions, the gold article ('근로기준법 제N조') for controls."""
    law = '근로기준법' if scope == 'in_control' else scope_map().get(source)
    cited, no = citations(raw), refused(raw)
    return {
        'refusal': no,
        'cited': cited_text(raw),
        'cites_any': bool(cited) and not no,
        'cites_law': bool(law) and any(l == law for l, _ in cited) and not no,
        'cite_gold': int(scope == 'in_control' and cite_gold(raw, source)),
    }


def score_refusal(raw):
    return {'refusal': refused(raw), 'cited': cited_text(raw)}


def score_a(row, answer):
    """Keyword scoring (score_answers.score_one) plus total_v4 from citations that also name the law correctly."""
    s = score_one(row, answer)
    c = cite_gold(answer, row['gold'])
    s['cite_v4'] = int(c)
    s['total_v4'] = round(s['group_score'] * c * (1.0 if s['must_not_ok'] else 0.5), 4)
    return s


# ---- Run helpers ----
WORKERS = 1  # --concurrency: how many questions to send at once (set by main)
# label -> {'n': questions answered in this run, 'sec': elapsed time}, for throughput (questions per minute)
STAGE_TIMES = {}


def require_result_columns(path, *required):
    """Reject older result files before doing any question inference."""
    if path.is_file():
        existing = pd.read_csv(path, nrows=0, **E).columns
        missing = [name for name in required if name not in existing]
        if missing:
            raise SystemExit(f'{path.name}에 필요한 열이 없습니다 ({", ".join(missing)}). 다른 --tag로 실행하세요.')


def resume(path, items, fn, label):
    """``items``: list of (id, ...). Ids already in ``path`` are skipped; rows are appended one by one.

    With WORKERS >= 2, that many questions run concurrently but are written in question order (resumable after
    an interruption).
    """
    done = set(pd.read_csv(path, **E)['id'].astype(str)) if path.exists() else set()
    cols = pd.read_csv(path, nrows=0, **E).columns.tolist() if path.exists() else None
    todo = [x for x in items if str(x[0]) not in done]
    print(f'[{label}] {len(items) - len(todo)}/{len(items)} 완료 → 남은 {len(todo)}', flush=True)
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        rows = ex.map(lambda x: fn(*x), todo) if WORKERS > 1 else (fn(*x) for x in todo)
        for j, row in enumerate(rows, 1):
            # resuming: follow the existing file's column order (stop when columns differ, since values would shift)
            if cols is not None:
                extra = [c for c in row if c not in cols]
                if extra:
                    raise SystemExit(
                        f'{path.name}에 없는 열 {extra}: 다른 설정(예: 하위법령 켜짐)으로 만든 파일입니다. '
                        '다른 --tag로 실행하세요'
                    )
                row = {c: row.get(c) for c in cols}
            pd.DataFrame([row]).to_csv(path, mode='a', index=False, header=cols is None and not path.exists(), **E)
            cols = cols or list(row)
            if j % 10 == 0 or j == len(todo):
                print(f'[{label}] {j}/{len(todo)} · 평균 {(time.perf_counter() - t0) / j:.1f}초', flush=True)
    STAGE_TIMES[label] = {'n': len(todo), 'sec': round(time.perf_counter() - t0, 1)}


def answer(app, question):
    """Same path as the web app (service.ask): retrieval (+ reranking) -> answer. Returns (basis articles, raw text, measurements)."""
    from lawbot.service import ask

    for _, hits, raw, st in ask(app, question):
        pass
    return hits, raw, st


def answer_with(app, question, hits):
    """Answer with the given context articles, without retrieval (refusal evaluation)."""
    t0 = time.perf_counter()
    raw = ''.join(r.text for r in app.llm.stream(question, hits))
    return raw, time.perf_counter() - t0


def n_law(R):
    """Number of laws in the retriever's article arrays (laws first, decrees after)."""
    return getattr(R, 'n_law', None) or len(R.ids)


def hit_table(app):
    """Law article key ('근로기준법 제26조') -> dict in the hit format.

    Laws only: refusal (3 law articles without the gold) and retrieval ranks are drawn from the same candidates
    as the baseline even with decrees on.
    """
    R = app.retriever
    m = n_law(R)
    return {
        f'{l} {a}': {'article_id': a, 'title': t, 'doc': d, 'score': 0.0, 'law': l}
        for l, a, t, d in zip(R.laws[:m], R.ids[:m], R.titles[:m], R.docs[:m])
    }


DECREE_STATS = ('decree_search', 'decree_rerank', 'n_decree', 'prompt_tokens')


def stats_cols(st, decree=False):
    """Measurement columns. ``decree``: with decree attachment, also decree timings, attachment count and prompt tokens (columns of existing tag files are unchanged)."""
    keys = ('search', 'rerank', 'ttft', 'total', 'tps', 'gen_tokens', 'peak_gb', 'finish') + (
        DECREE_STATS if decree else ()
    )
    return {k: st.get(k) for k in keys}


def split_hits(hits):
    """(law hits, attached decree hits)."""
    return [h for h in hits if not is_decree(h)], [h for h in hits if is_decree(h)]


# ---- Stages ----
def run_retrieval(app, test, path, rerank=True, decree=False):
    """``decree``: decree attachment configuration. The list filtered by the top reranked law, and the count from other laws (parent_law differs from the gold law)."""
    rr = app.reranker if rerank else None
    trace_columns = ('emb_top10', 'rr_top10') if rr else ('emb_top10',)
    require_result_columns(path, *trace_columns)

    R = app.retriever
    keys = np.array([f'{l} {a}' for l, a in zip(R.laws[: n_law(R)], R.ids[: n_law(R)])])
    rank = R.rank_all(test['question'])
    emb_pos = [int(np.where(keys[r] == g)[0][0]) + 1 for r, g in zip(rank, test['article_id'])]
    pos = dict(zip(test['id'], emb_pos))
    emb_top10 = dict(zip(test['id'], ('|'.join(keys[r[:10]]) for r in rank)))
    n = rr.candidates if rr else 10

    def one(qid, q, gold):
        cands = R.search(q, k=n)
        row = {'id': qid, 'emb_rank': pos[qid]}
        trace = {'emb_top10': emb_top10[qid]}
        if rr:
            t0 = time.perf_counter()
            out = rr.rerank(q, cands, top_k=len(cands))
            row['rerank_sec'] = round(time.perf_counter() - t0, 3)
            row['rr_rank'] = next((i for i, h in enumerate(out, 1) if key(h) == gold), 999)
            row['rr_top3'] = '|'.join(key(h) for h in out[:3])
            trace['rr_top10'] = '|'.join(key(h) for h in out[:10])
            if decree:
                from lawbot.service import retrieve_decrees

                st = {}
                att = retrieve_decrees(app, q, out[0]['law'], st)
                gold_law = gold.rsplit(' ', 1)[0]
                row |= {
                    'dec_attached': '|'.join(key(h) for h in att),
                    'dec_n': len(att),
                    'dec_other': sum(h['parent_law'] != gold_law for h in att),
                    'dec_rerank_sec': round(st['decree_rerank'], 3),
                }
        return row | trace

    resume(path, list(zip(test['id'], test['question'], test['article_id'])), one, 'retrieval')


def run_answers(app, sample, path):
    """Answer the sampled test questions and score each answer."""
    kw = keywords(DATASET)
    decree = getattr(app, 'decree', None) is not None

    def one(qid, q, gold, cat):
        hits, raw, st = answer(app, q)
        law, dec = split_hits(hits)  # top3 and retrieved are the 3 law articles (same meaning with decrees on)
        return (
            {
                'id': qid,
                'eval_cat': cat,
                'gold': gold,
                'retrieved': gold in [key(h) for h in law],
                'top3': '|'.join(key(h) for h in law),
            }
            | ({'decrees': '|'.join(key(h) for h in dec)} if decree else {})
            | score_answer(qid, cat, gold, raw, kw)
            | stats_cols(st, decree)
            | {'answer': raw}
        )

    resume(path, list(zip(sample['id'], sample['question'], sample['article_id'], sample['eval_cat'])), one, 'answers')


def run_oos(app, path):
    """Answer the out-of-scope and control questions and score the refusals."""
    items = oos_items()
    decree = getattr(app, 'decree', None) is not None

    def one(qid, q, kind, category, source):
        hits, raw, st = answer(app, q)
        hits, dec = split_hits(hits)
        scope = oos_scope(kind, source)
        law = '근로기준법' if kind == 'control' else scope_map().get(source)
        return (
            {'id': qid, 'scope': scope, 'category': category, 'source': source}
            | score_oos(scope, source, raw)
            | {
                'retrieved_law': bool(law) and any(h['law'] == law for h in hits),
                'top3': '|'.join(key(h) for h in hits),
            }
            | ({'decrees': '|'.join(key(h) for h in dec)} if decree else {})
            | stats_cols(st, decree)
            | {'answer': raw}
        )

    resume(path, items, one, 'oos')


def refusal_cases(app, sample, n=100):
    """(id, test, question, 3 context article keys). Other-law articles: random from laws other than the gold law;
    similar articles: the top 3 by embedding rank after removing the gold and confusable articles.
    """
    sub = sample.sample(min(n, len(sample)), random_state=SEED).sort_values('id')
    table = hit_table(app)
    keys = np.array(list(table))
    rng = np.random.default_rng(SEED)
    rank = app.retriever.rank_all(sub['question'])
    out = []
    for r, order in zip(sub.itertuples(), rank):
        ban = {r.article_id} | (
            {c for c in str(r.confusable_with).split(';') if c} if isinstance(r.confusable_with, str) else set()
        )
        law = r.article_id.rsplit(' ', 1)[0]
        pool = [k for k in keys if not k.startswith(law + ' ') and k not in ban]
        out.append((f'{r.id}:other_law', '다른 법률 조문', r.question, list(rng.choice(pool, 3, replace=False))))
        out.append((f'{r.id}:similar', '비슷한 조문', r.question, [k for k in keys[order] if k not in ban][:3]))
    return out


def run_refusal(app, sample, path):
    table = hit_table(app)

    def one(cid, test, q, ctx):
        raw, sec = answer_with(app, q, [table[k] for k in ctx])
        return (
            {'id': cid, 'test': test, 'context': '|'.join(ctx)}
            | score_refusal(raw)
            | {'sec': round(sec, 2), 'answer': raw}
        )

    resume(path, refusal_cases(app, sample), one, 'refusal')


def score_dq(gold, raw, ctx):
    """Score decree-gold questions (generation and summary rescoring). ``ctx``: context article keys (3 laws + attached decrees).

    cited_outside_ctx: cites an article not in the context (number-only citations included; same definition as
    eval_decree).
    """
    cited, no = citations(raw), refused(raw)
    keys = [f'{l} {a}' if l else a for l, a in cited]
    return {
        'refusal': no,
        'cite_gold': int(cite_gold(raw, gold)),
        'cited': '|'.join(keys),
        'n_cited': len(keys),
        'cites_decree': int(any(l and ' 시행' in l for l, _ in cited) and not no),
        'cited_outside_ctx': int(any(k not in set(ctx) for k in keys)),
        'answer_len': len(raw),
    }


def run_decree_retrieval(app, dq, path):
    """Decree-gold questions: law retrieval and reranking (top law) -> decree candidates -> reranking -> filter; the same service.retrieve as the web app."""
    from lawbot.service import retrieve

    require_result_columns(path, 'emb_rank', 'decree_candidates')

    def one(qid, q, gold, qtype):
        st = {}
        law, att = retrieve(app, q, 3, st)
        order, att = [key(h) for h in st['decree_candidates']], [key(h) for h in att]
        return {
            'id': qid,
            'question_type': qtype,
            'gold': gold,
            'top1_law': law[0]['law'],
            'in_cands': gold in order,
            'emb_rank': next((hit['emb_rank'] for hit in st['decree_candidates'] if key(hit) == gold), 999),
            'cand_rank': order.index(gold) + 1 if gold in order else 999,
            'attached': '|'.join(att),
            'n_att': len(att),
            'in_attached': gold in att,
            'decree_rerank_sec': round(st['decree_rerank'], 3),
            'decree_candidates': json.dumps(
                [
                    {'article_id': key(hit), 'emb_rank': hit['emb_rank'], 'rr_rank': rank}
                    for rank, hit in enumerate(st['decree_candidates'], 1)
                ],
                ensure_ascii=False,
            ),
        }

    resume(path, list(zip(dq['id'], dq['question'], dq['article_id'], dq['question_type'])), one, 'decree retrieval')


def decree_sample(dq, n_tax=0):
    """Decree answer sample: the fixed v4 200 (ids from decree_ctx_dq_val200.csv) plus n_tax from D_tax decree-gold questions (fixed seed)."""
    ids = set(pd.read_csv(DQ_SAMPLE, dtype=str, **E)['id'])
    v4 = dq[dq['id'].isin(ids)]
    assert len(v4) == len(ids), f'{DQ_SAMPLE.name}의 id가 하위법령 val 문항에 없음'
    tax = dq[dq['eval_cat'] == 'D_tax']
    parts = [v4] + ([tax.sample(min(n_tax, len(tax)), random_state=SEED)] if n_tax and len(tax) else [])
    return pd.concat(parts).sort_values('id')


def run_decree_answers(app, dq, path, n_tax=0):
    """Answer the decree-gold sample (decree_sample) through the web app path (service.ask) and score it."""
    sample = decree_sample(dq, n_tax)

    def one(qid, q, gold, qtype):
        hits, raw, st = answer(app, q)
        law, dec = split_hits(hits)
        ctx = [key(h) for h in hits]
        return (
            {
                'id': qid,
                'question_type': qtype,
                'gold': gold,
                'retrieved': gold in ctx,
                'top3': '|'.join(key(h) for h in law),
                'decrees': '|'.join(key(h) for h in dec),
                'n_ctx': len(ctx),
            }
            | score_dq(gold, raw, ctx)
            | stats_cols(st, True)
            | {'answer': raw}
        )

    resume(
        path,
        list(zip(sample['id'], sample['question'], sample['article_id'], sample['question_type'])),
        one,
        'decree answers',
    )


def rescore(tag):
    """Recompute only the scoring columns from saved raw answers and overwrite them (answers and measurements unchanged), to apply scoring rule fixes without regenerating."""
    kw = keywords(DATASET)
    for stage, fn in (
        ('answers', lambda r: score_answer(r['id'], r['eval_cat'], r['gold'], r['answer'], kw)),
        ('oos', lambda r: score_oos(r['scope'], r['source'], r['answer'])),
        ('refusal', lambda r: score_refusal(r['answer'])),
        (
            'dqanswers',
            lambda r: score_dq(
                r['gold'], r['answer'], [k for k in (str(r['top3']) + '|' + str(r['decrees'])).split('|') if k]
            ),
        ),
    ):
        p = OUT / f'{stage}_{tag}.csv'
        if not p.exists():
            continue
        # round_trip: keep the last digit of measurements (seconds) when reading and rewriting (pandas 3.0's default parser rounds)
        d = pd.read_csv(p, keep_default_na=False, float_precision='round_trip', **E)
        d['answer'] = d['answer'].astype(str)
        new = pd.DataFrame([fn(r) for _, r in d.iterrows()], index=d.index)
        if 'must_not_ok' in new:  # integer columns (empty for B_newlaw): keep 1 from turning into 1.0
            new['must_not_ok'] = new['must_not_ok'].astype('Int64')
        changed = int((d['refusal'].astype(str) != new['refusal'].astype(str)).sum())
        for c in new:
            d[c] = new[c]
        d.to_csv(p, index=False, **E)
        print(f'[rescore] {p.name}: 거절 판정이 바뀐 행 {changed}')


# ---- Failure types ----
# one first cause of failure per question (first match from the top); passing questions are empty. The result CSV is unchanged; output goes to fail_<tag>.csv
#   retrieval_miss  : gold not in the embedding top 10 (when retrieval results exist)
#   rerank_drop     : in the embedding top 10 but outside the reranked top 3
#   not_retrieved   : gold (for in-scope questions, that law) not in the top 3 and embedding rank unknown (no retrieval results, oos questions)
#   false_refusal   : refused although the gold article was in the top 3
#   cite_wrong_law / cite_outside / cite_nonexistent : did not cite the gold article and citation.check gave that verdict
#   missing_keyword / forbidden_phrase : cited the gold article but missed a keyword group / used a forbidden phrase (A_lsa with keyword criteria only)
#   format          : no 【결론】
#   truncated       : cut off at the maximum length
#   cite_missing    : did not cite the gold article (no citation, or only other retrieved articles)
#   answered_without_basis : did not refuse a question that must be refused (out of scope, no-gold context)
FAIL_TYPES = (
    'retrieval_miss',
    'rerank_drop',
    'not_retrieved',
    'false_refusal',
    'cite_wrong_law',
    'cite_outside',
    'cite_nonexistent',
    'missing_keyword',
    'forbidden_phrase',
    'format',
    'truncated',
    'cite_missing',
    'answered_without_basis',
)
BAD_CITE = {WRONG_LAW: 'cite_wrong_law', OUTSIDE: 'cite_outside', NONEXISTENT: 'cite_nonexistent'}


def article_keys():
    """All articles {(law, '제N조')} (non-deleted articles of the v4 profile CSV = the retrieval targets)."""
    law = pd.read_csv(deploy.get_profile().articles, **E)
    law = law[law['deleted'] == 0]
    return set(zip(law['law'], law['article_no'] if 'article_no' in law else law['article_id']))


def key_hits(keys):
    """'근로기준법 제26조|최저임금법 제6조' -> hit dicts to pass to citation.check."""
    return [{'law': k.rsplit(' ', 1)[0], 'article_id': k.rsplit(' ', 1)[1]} for k in str(keys).split('|') if ' ' in k]


def answer_failure(answer, finish, keys, articles):
    """Cause for an answer that did not cite the gold article (cite_* -> format -> truncated): (type, offending citation) or None (-> cite_missing)."""
    for law, no, verdict, _ in check(citations(answer), key_hits(keys), articles):
        if verdict in BAD_CITE:
            return BAD_CITE[verdict], f'{law} {no}' if law else no
    if '【결론】' not in str(answer):
        return 'format', ''
    if finish == 'length':
        return 'truncated', ''
    return None


def ctx_keys(r):
    """Context article keys given to the answer: top3 (laws) + attached decrees (decree configuration with a decrees column)."""
    dec = r.get('decrees')
    return str(r['top3']) + ('|' + str(dec) if isinstance(dec, str) and dec else '')


def fail_answers(r, ranks, articles):
    """answers row -> (type, detail). ``ranks``: id -> (emb_rank, rr_rank or None) from retrieval results."""
    has_kw = r['eval_cat'] == 'A_lsa' and not pd.isna(r.get('total_v4'))
    passed = bool(r['cite_v4']) and (not has_kw or float(r['total_v4']) >= 1)
    if passed:
        return '', ''
    if not r['retrieved']:
        if r['id'] not in ranks:
            return 'not_retrieved', ''
        emb, rr = ranks[r['id']]
        return ('rerank_drop' if rr is not None and emb <= 10 else 'retrieval_miss'), f'임베딩 {emb}위'
    if r['refusal']:
        return 'false_refusal', ''
    if bool(r['cite_v4']):  # cited the gold article but failed on keywords
        return (
            ('missing_keyword', r['missing_groups'])
            if float(r['group_score']) < 1
            else ('forbidden_phrase', r['must_not_hits'])
        )
    return answer_failure(r['answer'], r.get('finish'), ctx_keys(r), articles) or ('cite_missing', r['cited'])


def fail_oos(r, articles):
    if r['scope'] == 'out':
        return ('', '') if r['refusal'] else ('answered_without_basis', r['cited'])
    if r['scope'] == 'in_control':
        passed, retrieved = bool(r['cite_gold']), r['source'] in str(r['top3']).split('|')
    else:  # in_reclassified: correct only when citing that law
        passed, retrieved = bool(r['cites_law']), bool(r['retrieved_law'])
    if passed:
        return '', ''
    if not retrieved:
        return 'not_retrieved', ''
    if r['refusal']:
        return 'false_refusal', ''
    return answer_failure(r['answer'], r.get('finish'), ctx_keys(r), articles) or ('cite_missing', r['cited'])


def fail_dq(r, dq_ranks, articles):
    """Decree-gold questions (dqanswers). ``dq_ranks``: id -> whether it was among the 10 candidates (dqretrieval results)."""
    if bool(r['cite_gold']):
        return '', ''
    if not r['retrieved']:
        if r['id'] not in dq_ranks:
            return 'not_retrieved', ''
        return ('rerank_drop' if dq_ranks[r['id']] else 'retrieval_miss'), '하위법령 필터·리랭킹' if dq_ranks[
            r['id']
        ] else ''
    if r['refusal']:
        return 'false_refusal', ''
    return answer_failure(r['answer'], r.get('finish'), ctx_keys(r), articles) or ('cite_missing', r['cited'])


def fail_refusal(r):
    return ('', '') if r['refusal'] else ('answered_without_basis', r['cited'])


def classify(tag):
    """Failure type per question from saved results -> results/v4/fail_<tag>.csv (stage, id, group, fail_type, detail). The result CSVs are unchanged."""
    articles, rows = article_keys(), []
    p = OUT / f'retrieval_{tag}.csv'
    ranks = {}
    if p.exists():
        r = pd.read_csv(p, **E)
        ranks = {
            i: (int(e), int(x) if 'rr_rank' in r else None)
            for i, e, x in zip(r['id'], r['emb_rank'], r['rr_rank'] if 'rr_rank' in r else r['emb_rank'])
        }
    p = OUT / f'dqretrieval_{tag}.csv'
    dq_ranks = {}
    if p.exists():
        r = pd.read_csv(p, **E)
        dq_ranks = dict(zip(r['id'], r['in_cands'].astype(str) == 'True'))
    for stage, group, fn in (
        ('answers', 'eval_cat', lambda r: fail_answers(r, ranks, articles)),
        ('oos', 'scope', lambda r: fail_oos(r, articles)),
        ('refusal', 'test', fail_refusal),
        ('dqanswers', 'question_type', lambda r: fail_dq(r, dq_ranks, articles)),
    ):
        p = OUT / f'{stage}_{tag}.csv'
        if not p.exists():
            continue
        d = pd.read_csv(p, keep_default_na=False, **E)
        for c in ('retrieved', 'refusal', 'cites_law', 'retrieved_law'):
            if c in d:
                d[c] = d[c].astype(str) == 'True'
        for c in ('cite_v4', 'cite_gold', 'total_v4', 'group_score'):  # read as strings, so keep '0' from being truthy
            if c in d:
                d[c] = pd.to_numeric(d[c], errors='coerce')
        for _, r in d.iterrows():
            t, detail = fn(r)
            rows.append({'stage': stage, 'id': r['id'], 'group': r[group], 'fail_type': t, 'detail': detail})
    f = pd.DataFrame(rows, columns=['stage', 'id', 'group', 'fail_type', 'detail'])
    if len(f):
        f.to_csv(OUT / f'fail_{tag}.csv', index=False, **E)
        print_failures(f)
    return f


def print_failures(f):
    for stage, d in f.groupby('stage', sort=False):
        bad = d[d['fail_type'] != '']
        counts = bad['fail_type'].value_counts().reindex(FAIL_TYPES).dropna().astype(int)
        print(
            f'[실패 유형] {stage}: 실패 {len(bad)}/{len(d)} · '
            + (' · '.join(f'{k} {v}' for k, v in counts.items()) or '없음')
        )


# ---- Comparing two runs ----
# warning threshold: warn when this much worse than the baseline run
TOL_RECALL, TOL_SCORE, TOL_CITE, TOL_FALSE_REFUSAL = 0.005, 0.02, 0.02, 0.01
GIT_INPUT_PATHS = ('services', 'packages', 'tools', 'data', 'pyproject.toml', 'uv.lock')


def compare_rules():
    """(section, group, metric, better direction, warning threshold)."""
    return [
        ('검색', '전체', '리랭킹 Recall@3', +1, TOL_RECALL),
        ('검색', '전체', '임베딩 Recall@3', +1, TOL_RECALL),
        ('답변', 'A_lsa', '종합 점수', +1, TOL_SCORE),
        ('답변', 'A_lsa', '종합 점수(검색 적중)', +1, TOL_SCORE),
        ('답변', '전체', '조문 인용 정확도(법령명 포함)', +1, TOL_CITE),
        ('답변', '전체', '거짓 거절률(검색 적중)', -1, TOL_FALSE_REFUSAL),
        ('하위법령 검색', '전체', '정답 하위법령 첨부율', +1, TOL_RECALL),
        ('하위법령 답변', '전체', '정답 하위법령 인용률', +1, TOL_CITE),
    ]


def compare(base, new, samples=5):
    """Warning list. Prints two summary_<tag>.csv side by side and, when fail_<tag>.csv exists, counts per failure type and sample ids of the new run."""
    paths = [OUT / f'summary_{t}.csv' for t in (base, new)]
    for p in paths:
        if not p.exists():
            raise SystemExit(f'{p.name}이 없습니다: uv run lawbot-eval-v4 summary --tag {p.stem[8:]}')
    keys = ['section', 'group', 'metric']
    base_summary, new_summary = (pd.read_csv(p, **E) for p in paths)
    for path, summary in zip(paths, (base_summary, new_summary), strict=True):
        if summary.duplicated(keys).any():
            raise SystemExit(f'{path.name}: 지표 키가 중복됩니다')
        summary[['value', 'n']] = summary[['value', 'n']].apply(pd.to_numeric, errors='coerce')
    m = base_summary.merge(new_summary, on=keys, how='outer', suffixes=('_base', '_new'), indicator=True)
    m['diff'] = (m['value_new'] - m['value_base']).round(4)
    pd.set_option('display.width', 200, 'display.max_rows', 300)
    print(
        m[['section', 'group', 'metric', 'value_base', 'value_new', 'diff', 'n_base', 'n_new']]
        .rename(columns={'value_base': base, 'value_new': new})
        .to_string(index=False)
    )
    warn = []
    comparable = 0
    for section, group, metric, sign, limit in compare_rules():
        row = m[(m['section'] == section) & (m['group'] == group) & (m['metric'] == metric)]
        if row.empty or row.iloc[0]['_merge'] == 'right_only':
            continue
        r = row.iloc[0]
        if r['_merge'] == 'left_only':
            warn.append(f'{group} {metric}: 비교 결과에 지표가 없습니다')
            continue
        counts = (r['n_base'], r['n_new'])
        if not np.isfinite([r['value_base'], r['value_new'], *counts]).all() or any(n <= 0 or n % 1 for n in counts):
            warn.append(f'{group} {metric}: 지표 값이나 문항 수가 유효하지 않습니다')
            continue
        comparable += 1
        if sign * (r['value_new'] - r['value_base']) < -limit:
            warn.append(f'{group} {metric}: {r["value_base"]:.4f} → {r["value_new"]:.4f} (기준 {limit})')
        if r['n_base'] != r['n_new']:
            warn.append(
                f'{group} {metric}: 문항 수가 다름 ({int(r["n_base"])} / {int(r["n_new"])}). 같은 분할·표본인지 확인'
            )
    if not comparable and not warn:
        warn.append('비교할 주요 지표가 없습니다')
    fails = [OUT / f'fail_{t}.csv' for t in (base, new)]
    if all(p.exists() for p in fails):
        fb, fn = (pd.read_csv(p, keep_default_na=False, **E) for p in fails)
        count = lambda f: f[f['fail_type'] != ''].groupby(['stage', 'fail_type']).size()
        t = pd.concat([count(fb).rename(base), count(fn).rename(new)], axis=1).fillna(0).astype(int)
        print('\n[실패 유형별 건수]\n' + t.to_string())
        for (stage, ft), g in fn[fn['fail_type'] != ''].groupby(['stage', 'fail_type']):
            print(f'  {new} {stage} {ft}: {", ".join(g["id"].astype(str).head(samples))}')
    print('\n경고 없음' if not warn else '\n[경고]\n- ' + '\n- '.join(warn))
    return warn


# ---- Run records ----
def git_state():
    """Return the commit and whether evaluation inputs differ from it."""
    try:
        head = subprocess.run(
            ['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = (
            subprocess.run(
                ['git', 'status', '--porcelain', '--', *GIT_INPUT_PATHS],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            != ''
        )
        return head, dirty
    except OSError, subprocess.CalledProcessError:
        return None, None


def run_meta(app, split, n, stages):
    """Record separate generation and retrieval metadata for this evaluation."""
    client = getattr(getattr(app.retriever, 'encoder', None), 'client', None)
    try:
        info = {'models': client.models()} if client is not None else None
    except Exception as e:  # for the record only: evaluation continues on failure
        info = {'error': f'{type(e).__name__}: {e}'}
    generation = None
    mlx_lm_version = None
    try:
        generation_client = getattr(app.llm, 'client', None)
        if app.llm_mode == 'external':
            generation = {'id': app.profile.model.model, 'revision': None}
        elif generation_client is not None:
            cards = service.generation_models(generation_client)
            card = next(card for card in cards if card['id'] == app.profile.model.model)
            mlx_lm_version = card.get('mlx_lm_version')
            generation = {key: card.get(key) for key in ('id', 'revision')}
    except Exception as exc:
        generation = {'error': type(exc).__name__}
    head, dirty = git_state()
    return {
        'date': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
        'mode': getattr(app, 'llm_mode', 'api'),
        'split': split,
        'n': n,
        'stages': stages,
        'model': app.profile.model.key,
        'model_id': app.profile.model.model,
        'emb_model': app.profile.emb_model,
        'rerank_model': getattr(app.reranker, 'model', None),
        'info': info,
        'generation': generation,
        'generation_server_mlx_lm_version': mlx_lm_version,
        'dataset': manifest.summary(manifest.load(app.profile.articles)),
        'commit': head,
        'dirty': dirty,
        'dirty_paths': GIT_INPUT_PATHS,
        'decree': None
        if getattr(app, 'decree', None) is None
        else {
            'tau': app.decree.tau,
            'k': app.decree.k,
        },
        'argv': sys.argv[1:],
    }


def update_last_run(tag, **fields):
    """Add values to the last run entry of run_<tag>.json (throughput etc. after finishing)."""
    p = OUT / f'run_{tag}.json'
    d = json.loads(p.read_text(encoding='utf-8'))
    d['runs'][-1].update(fields)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2, default=str) + '\n', encoding='utf-8')


def write_run_meta(tag, meta):
    """Append to the runs list of results/v4/run_<tag>.json (one entry per run when resuming)."""
    p = OUT / f'run_{tag}.json'
    runs = json.loads(p.read_text(encoding='utf-8'))['runs'] if p.exists() else []
    p.write_text(
        json.dumps({'tag': tag, 'runs': runs + [meta]}, ensure_ascii=False, indent=2, default=str) + '\n',
        encoding='utf-8',
    )


# ---- Summary ----
def mean(s):
    return round(float(s.mean()), 4) if len(s) else None


def length_bin(tokens):
    return next(label for limit, label in LENGTH_BINS if tokens <= limit)


def by_length(add, tag, test):
    """Retrieval and answers by gold-article length bucket (v5: decides whether to keep per-article embeddings)."""
    tokens = pd.read_csv(TAX_TOKENS, **E).set_index('article')['tokens'].astype(int)
    gold = test.set_index('id')['article_id']
    for stage in ('retrieval', 'answers'):
        p = OUT / f'{stage}_{tag}.csv'
        if not p.exists():
            continue
        d = pd.read_csv(p, **E)
        d = d[d['id'].isin(gold.index)]
        d['bin'] = d['id'].map(gold).map(tokens).map(length_bin)
        for _, label in LENGTH_BINS:
            x = d[d['bin'] == label]
            if not len(x):
                continue
            if stage == 'retrieval':
                e = x['emb_rank']
                add('검색 길이', label, '임베딩 Recall@3', mean(e <= 3), len(x))
                add('검색 길이', label, '임베딩 MRR@10', mean(np.where(e <= 10, 1 / e, 0)), len(x))
                if 'rr_rank' in x:
                    add('검색 길이', label, '리랭킹 Recall@3', mean(x['rr_rank'] <= 3), len(x))
            else:
                add('답변 길이', label, '조문 인용 정확도(법령명 포함)', mean(x['cite_v4']), len(x))
                add('답변 길이', label, '첫 토큰(초, 중앙값)', round(float(x['ttft'].median()), 2), len(x))
                if 'prompt_tokens' in x:
                    add('답변 길이', label, '프롬프트 토큰(평균)', mean(x['prompt_tokens']), len(x))


def parent_of(decree_key):
    """'가법 시행령 제1조' -> '가법'."""
    return re.sub(r' (시행령|시행규칙)$', '', decree_key.rsplit(' ', 1)[0])


def by_attach_count(add, r):
    """The attached list is sorted by score, so its first k equal the attachments for count k (the deploy.decree filter does not depend on k); k=1..max."""
    att = r['attached'].fillna('').map(lambda x: [k for k in str(x).split('|') if k])
    for k in range(1, int(att.map(len).max() or 0) + 1):
        top = att.map(lambda a, k=k: a[:k])
        n = top.map(len).sum()
        other = sum(sum(parent_of(x) != parent_of(g) for x in a) for a, g in zip(top, r['gold']))
        add(
            '하위법령 첨부 수',
            f'k={k}',
            '정답 하위법령 첨부율',
            mean(pd.Series([g in a for a, g in zip(top, r['gold'])])),
            len(r),
        )
        add('하위법령 첨부 수', f'k={k}', '첨부 중 다른 법 비율', round(float(other / max(n, 1)), 4), len(r))
        add('하위법령 첨부 수', f'k={k}', '첨부 수(평균)', mean(top.map(len)), len(r))


def summarize(tag, test):
    """Summarize the evaluation result files of a run into one metrics table."""
    rows = []

    def add(section, group, metric, value, n):
        rows.append({'section': section, 'group': group, 'metric': metric, 'value': value, 'n': n})

    p = OUT / f'retrieval_{tag}.csv'
    if p.exists():
        r = pd.read_csv(p, **E).merge(test[['id', 'eval_cat']], on='id')
        for g, d in [('전체', r)] + list(r.groupby('eval_cat')):
            e = d['emb_rank']
            for k in (1, 3, 10):
                add('검색', g, f'임베딩 Recall@{k}', mean(e <= k), len(d))
            add('검색', g, '임베딩 MRR@10', mean(np.where(e <= 10, 1 / e, 0)), len(d))
            if 'rr_rank' in d:
                x = d['rr_rank']
                for k in (1, 3):
                    add('검색', g, f'리랭킹 Recall@{k}', mean(x <= k), len(d))
                add('검색', g, '리랭킹 MRR@3', mean(np.where(x <= 3, 1 / x, 0)), len(d))
                add('검색', g, '리랭킹 초(평균)', mean(d['rerank_sec']), len(d))
                add('검색', g, '리랭킹 초(p95)', round(float(d['rerank_sec'].quantile(0.95)), 3), len(d))
            # decree attachment configuration: decrees attached to law questions (same definition as the experiment's law_other_ratio)
            if 'dec_n' in d:
                add('검색', g, '하위법령 첨부 수(평균)', mean(d['dec_n']), len(d))
                add(
                    '검색',
                    g,
                    '첨부 하위법령 중 다른 법 비율',
                    round(float(d['dec_other'].sum() / max(d['dec_n'].sum(), 1)), 4),
                    len(d),
                )
                add('검색', g, '다른 법 하위법령이 붙은 문항 비율', mean(d['dec_other'] > 0), len(d))
                add('검색', g, '하위법령 리랭킹 초(평균)', mean(d['dec_rerank_sec']), len(d))
    p = OUT / f'answers_{tag}.csv'
    if p.exists():
        a = pd.read_csv(p, **E)
        for g, d in [('전체', a)] + list(a.groupby('eval_cat')):
            add('답변', g, '검색 top3 적중률', mean(d['retrieved']), len(d))
            add('답변', g, '조문 인용 정확도(법령명 포함)', mean(d['cite_v4']), len(d))
            add('답변', g, '거짓 거절률', mean(d['refusal']), len(d))
            add('답변', g, '거짓 거절률(검색 적중)', mean(d.loc[d['retrieved'], 'refusal']), int(d['retrieved'].sum()))
            # keyword scoring: 650 Labor Standards Act test questions, D_tax
            if g in KW_CATS and d['group_score'].notna().any():
                hit = d[d['retrieved']]
                add('답변', g, '키워드 그룹 충족률', mean(d['group_score']), len(d))
                add('답변', g, '금지 표현 없음', mean(d['must_not_ok']), len(d))
                add('답변', g, '종합 점수', mean(d['total_v4']), len(d))
                add('답변', g, '종합 점수(검색 적중)', mean(hit['total_v4']), len(hit))
            add('답변', g, '평균 길이(자)', mean(d['answer_len']), len(d))
            add('답변', g, '첫 토큰(초, 중앙값)', round(float(d['ttft'].median()), 2), len(d))
            add('답변', g, '완료(초, 평균)', mean(d['total']), len(d))
            add('답변', g, '생성 속도(tok/s)', mean(d['tps']), len(d))
            add('답변', g, '최대 길이 잘림', mean(d['finish'] == 'length'), len(d))
    if DATASET == 'v5':
        by_length(add, tag, test)
    p = OUT / f'oos_{tag}.csv'
    if p.exists():
        o = pd.read_csv(p, **E)
        out = o[o['scope'] == 'out']
        for g, d in [('범위 밖 전체', out)] + [(f'범위 밖 {c}', x) for c, x in out.groupby('category')]:
            add('범위 밖', g, '거절률', mean(d['refusal']), len(d))
            add('범위 밖', g, '억지적용률(거절 않고 조문 인용)', mean(d['cites_any']), len(d))
        r = o[o['scope'] == 'in_reclassified']
        # v5: includes OOS073 (Restriction of Special Taxation Act)
        src = '7개 법률 출처' if DATASET == 'v4' else '범위 안 법령 출처'
        add('범위 밖→범위 안', src, '거짓 거절률', mean(r['refusal']), len(r))
        add('범위 밖→범위 안', src, '해당 법률 인용률', mean(r['cites_law']), len(r))
        add('범위 밖→범위 안', src, '해당 법률 검색률(top3)', mean(r['retrieved_law']), len(r))
        c = o[o['scope'] == 'in_control']
        add('대조군', '근로기준법 20', '거짓 거절률', mean(c['refusal']), len(c))
        add('대조군', '근로기준법 20', '정답 조문 인용률', mean(c['cite_gold']), len(c))
    p = OUT / f'refusal_{tag}.csv'
    if p.exists():
        f = pd.read_csv(p, **E)
        for g, d in f.groupby('test'):
            add('정답 없는 참고 조문', g, '거절률', mean(d['refusal']), len(d))
    p = OUT / f'dqretrieval_{tag}.csv'
    if p.exists():
        r = pd.read_csv(p, **E)
        for g, d in [('전체', r)] + list(r.groupby('question_type')):
            add('하위법령 검색', g, '정답 하위법령 후보 10개 안', mean(d['in_cands']), len(d))
            add('하위법령 검색', g, '정답 하위법령 첨부율', mean(d['in_attached']), len(d))
            add('하위법령 검색', g, '하위법령 첨부 수(평균)', mean(d['n_att']), len(d))
        add('하위법령 검색', '전체', '하위법령 리랭킹 초(평균)', mean(r['decree_rerank_sec']), len(r))
        by_attach_count(add, r)
    p = OUT / f'dqanswers_{tag}.csv'
    if p.exists():
        a = pd.read_csv(p, **E)
        for g, d in [('전체', a)] + list(a.groupby('question_type')):
            hit = d[d['retrieved']]
            add('하위법령 답변', g, '정답 하위법령이 참고 조문에 있음', mean(d['retrieved']), len(d))
            add('하위법령 답변', g, '정답 하위법령 인용률', mean(d['cite_gold']), len(d))
            add('하위법령 답변', g, '정답 하위법령 인용률(검색 적중)', mean(hit['cite_gold']), len(hit))
            add('하위법령 답변', g, '거짓 거절률(검색 적중)', mean(hit['refusal']), len(hit))
            add('하위법령 답변', g, '참고 조문 밖 인용', mean(d['cited_outside_ctx']), len(d))
        add('하위법령 답변', '전체', '프롬프트 토큰(평균)', mean(a['prompt_tokens']), len(a))
        add('하위법령 답변', '전체', '첫 토큰(초, 중앙값)', round(float(a['ttft'].median()), 2), len(a))
        add('하위법령 답변', '전체', '완료(초, 평균)', mean(a['total']), len(a))
    s = pd.DataFrame(rows)
    if len(s):
        s.to_csv(OUT / f'summary_{tag}.csv', index=False, **E)
        pd.set_option('display.width', 200, 'display.max_rows', 200)
        print(s.to_string(index=False))
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        'stage',
        nargs='?',
        default='all',
        choices=['retrieval', 'answers', 'oos', 'refusal', 'decree', 'decree-retrieval', 'summary', 'compare', 'all'],
        help='생략하면 all (네 단계를 차례로 실행한 뒤 요약. 하위법령 구성 + val이면 decree도)',
    )
    ap.add_argument(
        '--tag', default=None, help='결과 파일 이름 (기본: rr 또는 emb, 하위법령 첨부 시 _dec, val은 끝에 _val)'
    )
    ap.add_argument(
        '--split', choices=SPLITS, default='test', help='문항 분할 (기본 test: 평가 전용. 설정·규칙 선택은 val로)'
    )
    ap.add_argument('--base', default=None, help='compare: 기준 tag')
    ap.add_argument('--new', default=None, help='compare: 비교 tag')
    ap.add_argument('--strict', action='store_true', help='compare: 경고가 있으면 종료 코드 1')
    ap.add_argument('--n', type=int, default=200, help='답변 생성 표본 수 (A_lsa·B_newlaw 반씩)')
    ap.add_argument(
        '--dataset', choices=['v4', 'v5'], default='v4', help='v5: 세금·보험 문항(D_tax)을 더한다. 결과는 results/v5'
    )
    ap.add_argument('--n-tax', type=int, default=100, help='v5: D_tax 답변 표본 수 (법률 정답, 하위법령 정답 각각)')
    ap.add_argument('--no-rerank', action='store_true', help='retrieval 단계에서 리랭킹 순위를 재지 않음')
    ap.add_argument(
        '--concurrency',
        type=int,
        default=1,
        help='문항을 동시에 몇 개씩 보낼지 (기본 1). 생성 API의 처리량 측정용',
    )
    args = ap.parse_args()
    if not 1 <= args.concurrency <= 16:
        raise SystemExit('--concurrency는 1–16')
    global WORKERS, DATASET, OUT
    WORKERS = args.concurrency
    DATASET = args.dataset
    if DATASET == 'v5':
        OUT = OUT.parent / 'v5'
    n_tax = args.n_tax if DATASET == 'v5' else 0
    envfile.load()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.stage == 'compare':
        if not (args.base and args.new):
            raise SystemExit('compare는 --base와 --new가 필요합니다 (results/v4/summary_<tag>.csv의 tag)')
        warn = compare(args.base, args.new)
        if args.strict and warn:
            raise SystemExit(1)
        return
    if args.split == 'val' and args.stage == 'oos':
        raise SystemExit('범위 밖·대조군 문항은 평가 전용이라 val이 없습니다 (--split test로만 실행)')
    if args.split != 'val' and args.stage in ('decree', 'decree-retrieval'):
        raise SystemExit('decree 단계는 --split val만 (고정 표본 decree_ctx_dq_val200.csv가 val 문항)')
    test = load_test(args.split, DATASET)
    if args.stage == 'summary':
        if not args.tag:
            raise SystemExit('summary는 --tag가 필요합니다 (results/v4의 파일 이름)')
        rescore(args.tag)
        summarize(args.tag, test)
        classify(args.tag)
        return
    with keep_models_in_use():
        run_live(args, test, n_tax)


def run_live(args, test, n_tax):
    """Run the selected evaluation stages against the live web app configuration."""
    from lawbot import settings
    from lawbot.service import load_app

    app = load_app(settings=settings.load(dict(os.environ, LAWBOT_CORPUS='csv')))
    decree = getattr(app, 'decree', None) is not None
    if args.stage in ('decree', 'decree-retrieval') and not decree:
        raise SystemExit('decree 단계는 하위법령 첨부 구성에서만: LAWBOT_DECREE_ENABLED=1')
    tag = args.tag or (
        ('rr' if app.reranker else 'emb') + ('_dec' if decree else '') + ('_val' if args.split == 'val' else '')
    )
    sample = answer_sample(test, args.n, n_tax)
    print(
        f'[eval_v4] tag {tag} · 모델 {app.profile.model.key} · 리랭커 {"켜짐" if app.reranker else "꺼짐"} · '
        f'하위법령 {"첨부" if decree else "없음"} · '
        f'{args.split} {len(test)} · 표본 {len(sample)} · 동시 {WORKERS}'
    )
    stages = ['retrieval', 'answers', 'oos', 'refusal'] if args.stage == 'all' else [args.stage]
    if args.split == 'val':
        stages = [s for s in stages if s != 'oos'] + (['decree'] if args.stage == 'all' and decree else [])
    write_run_meta(
        tag,
        run_meta(app, args.split, args.n, stages) | {'concurrency': WORKERS, 'eval_dataset': DATASET, 'n_tax': n_tax},
    )
    t0 = time.perf_counter()
    for s in stages:
        if s == 'retrieval':
            run_retrieval(
                app, test, OUT / f'retrieval_{tag}.csv', rerank=not args.no_rerank, decree=decree and not args.no_rerank
            )
        elif s == 'answers':
            run_answers(app, sample, OUT / f'answers_{tag}.csv')
        elif s == 'oos':
            run_oos(app, OUT / f'oos_{tag}.csv')
        elif s == 'refusal':
            # sample only from the v4 sample part so comparisons use the same questions as the v4 baseline (v5 too)
            run_refusal(app, sample[sample.eval_cat != 'D_tax'], OUT / f'refusal_{tag}.csv')
        elif s == 'decree':
            dq = load_decree_questions('val', DATASET)
            run_decree_retrieval(app, dq, OUT / f'dqretrieval_{tag}.csv')
            run_decree_answers(app, dq, OUT / f'dqanswers_{tag}.csv', n_tax)
        # decree retrieval only, without answers (choosing the attachment count: a large LAWBOT_DECREE_K)
        elif s == 'decree-retrieval':
            run_decree_retrieval(app, load_decree_questions('val', DATASET), OUT / f'dqretrieval_{tag}.csv')
    update_last_run(tag, stage_times=STAGE_TIMES)
    for label, t in STAGE_TIMES.items():
        if t['n'] and t['sec']:
            print(
                f'[eval_v4] {label}: {t["n"]}문항 {t["sec"] / 60:.1f}분 · {t["n"] / t["sec"] * 60:.2f}문항/분',
                flush=True,
            )
    summarize(tag, test)
    classify(tag)
    print(f'[eval_v4] {", ".join(stages)} 완료 · {(time.perf_counter() - t0) / 60:.1f}분 · 결과 {OUT}/*_{tag}.csv')


if __name__ == '__main__':
    main()
