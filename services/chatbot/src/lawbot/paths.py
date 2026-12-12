"""Repository paths of the web app's data, prompts and evaluation files."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]  # services/chatbot/src/lawbot/paths.py -> repo root
# model folders (models/) are read by the model server (LAWBOT_SERVE_* in .env)
DATA, RESULTS = ROOT / 'data', ROOT / 'results'

EVAL = DATA / 'labor_eval_keywords.csv'  # keyword scoring criteria for Labor Standards Act questions (eval_v4 A_lsa)

# ---- v4 web app data ----
# can also be overridden with environment variables (LAWBOT_V4_ARTICLES etc., lawbot.deploy); check with uv run python -m lawbot.check_deploy
V4_ARTICLES = DATA / 'v4' / 'articles_v4.csv'  # 415 non-deleted articles of 7 laws
# 415 law + 273 decree + 124 rule articles (decree attachment)
V4_DECREE_ARTICLES = DATA / 'v4' / 'law_articles_v4_decree.csv'
V4_QA = DATA / 'v4' / 'qa_full_v4.csv'  # 7,618 v4 questions with gold articles prefixed by law name
# train/val/test per question (split_emb); the 2,075 test questions are for evaluation only
V4_SPLIT = DATA / 'v4' / 'split_v4.csv'
# v4 Pro concise system prompt (draft for the untuned 27B, not the training system prompt)
V4_SYSTEM_CONCISE = DATA / 'v4' / 'system_v4_concise.txt'

V5_SYSTEM_CONCISE = DATA / 'v5' / 'system_v5_concise.txt'
