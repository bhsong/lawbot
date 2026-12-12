"""Build the two article CSVs from the Legalize KR source and a reference date.

    git clone --bare --filter=blob:none https://github.com/legalize-kr/legalize-kr ../legalize-kr
    uv run lawbot-build-articles --repo ../legalize-kr --asof 2026-10-20 --out-dir data/v4 [--check] [--scope list.csv]

Output (UTF-8 BOM, LF line endings)
- articles_<version>.csv: every law in the shared scope plus articles selected with --scope; version is
  --version (default v4)
- law_articles_<version>_decree.csv: laws + enforcement decrees and rules (row order from docs())
- --check: write nothing and compare byte for byte with the existing files in out-dir (exit code 1 when different)
- --scope: for laws listed in the CSV (law, kind, article_no), only the listed articles and their supplementary
  special cases, placed after the whole-law documents
- without --scope: only whole documents of the laws in the fixed v4 manifest

Rules (the same for every document)
- File: under kr/<law name without spaces>/, the file whose front-matter `제목` in the reference-date version is
  the document name and that is not a repeal commit
- Assembly: walk the file history (commit date = promulgation date) from the oldest version with promulgation
  date <= reference date, tag articles that changed from the previous version (including additions and
  deletions) and chapter titles with that amendment's effective date, and apply only changes effective on or
  before the reference date. The effective date is the front-matter `시행일자`; articles and chapters named in
  the '다만' of supplementary Article 1 take that date (the whole article even if only part is named; the
  earliest date when it varies by workplace size)
- Start: from the last full revision (or enactment) in effect on the reference date; earlier versions do not
  continue into the current text
- Articles in another act's supplementary provision ('부칙(정부조직법) <…>') belong to that act, so only the
  front-matter `시행일자` is used
- When a later amendment changes an article that still has a pending amendment, it cannot be split per article:
  the latest text ends with `[주의: YYYY.M.D. 시행 예정인 개정 내용이 함께 들어 있음]`
- Supplementary special cases: when a supplementary article replaces a main-text article (within scope for
  scope-list documents) with '제N조…에도 불구하고', its deadline ('…까지') is after the reference date and the
  provision is in effect, it is added as a `부칙<제N호>제M조` row (chapter = the supplementary heading)
- Source formatting changes (whitespace, removal of trailing `[시행일]` notes) are not amendments
- effective_date: the effective date of the amendment that last changed the article
- Validity periods: expired supplementary amendment provisions are deleted=1 when the article number and title
  match; paragraphs that match the amended text get `[실효: YYYY.M.D.까지 유효]`. Sentences outside the handled
  cases are reported.
- Text: bold markers, `\\.` escapes, indentation and blank lines removed. Appended tables and forms are links
  only and are not included
- Deletion: deleted=1 when there is no title and the text is empty or starts with '삭제'
- chapter: chapter (and section) titles without amendment markers
- Links: article references in the text. Same document -> related_ids (excluding itself); parent document
  ('법 제N조', plus '영 제N조' for rules, and '제N조' lists continued only by connectives) -> parent_ids;
  child_ids are the reverse. Missing or deleted articles are never linked. '부칙 제N조' and other laws' articles
  are not included.
"""

from __future__ import annotations

import argparse
import calendar
import datetime as dt
import io
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from functools import cached_property
from itertools import batched
from pathlib import Path

import pandas as pd

from lawbot import manifest
from lawbot.paths import DATA, V4_ARTICLES
from lawbot_common import law_scope

TAX_SCOPE = DATA / 'v5' / 'scope_tax.csv'
KINDS = ['법률', '시행령', '시행규칙']
LAW_COLS = ['law', 'article_id', 'article_no', 'title', 'chapter', 'deleted', 'text', 'effective_date', 'related_ids']
DECREE_COLS = [*LAW_COLS, 'kind', 'parent_law', 'parent_ids', 'child_ids']


def csv_names(version):
    """File names of (law CSV, law + decree CSV)."""
    return f'articles_{version}.csv', f'law_articles_{version}_decree.csv'


LAW_CSV, DECREE_CSV = csv_names('v4')  # names used by automatic updates (data/live) and v4

ART = r'제(\d+)조(?:의(\d+))?'
HEAD = re.compile(r'^##### 제(\d+)조(?:의(\d+))?(?:\s*\((.*)\))?\s*$')
SECTION = re.compile(r'^(#{2,4}) (제\d+(?:장|절)(?:의\d+)?.*?)\s*(?:<(?:개정|신설)[^<>]*>)?\s*$')


# ── git ──────────────────────────────────────────────────────────────


BLOB_BATCH_SIZE = 128


class Repo:
    """Read the legalize-kr repository: file history with one git log, content with cat-file --batch (calling per file and version is slow)."""

    def __init__(self, path):
        self.path = Path(path)
        # path -> [(sha, promulgation date, title)], newest first
        self.history: dict[str, list[tuple[str, str, str]]] = {}
        self._blobs: dict[tuple[str, str], str] = {}
        self._oids: dict[tuple[str, str], str] = {}

    def _command(self, *args):
        return ['git', '-C', str(self.path), '-c', 'core.quotepath=off', *args]

    def git(self, *args):
        return subprocess.run(
            self._command(*args),
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def head(self):
        return self.git('rev-parse', 'HEAD').strip()

    def load_history(self, paths):
        out = self.git('log', '--format=@%H %ad %s', '--date=short', '--name-only', 'HEAD', '--', *paths)
        cur = None
        for line in out.splitlines():
            if line.startswith('@'):
                sha, date, subject = line[1:].split(' ', 2)
                cur = (sha, date, subject)
            elif line.strip() and cur:
                self.history.setdefault(line.strip(), []).append(cur)

    def show(self, sha, path):
        return self.show_many([(sha, path)])[0]

    def _config(self, *args):
        try:
            return self.git('config', *args)
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 1:
                raise
            return ''

    @cached_property
    def _promisor_remote(self):
        config = self._config('--type=bool', '--get-regexp', r'^remote\..*\.promisor$')
        entries = dict(line.split(maxsplit=1) for line in config.splitlines())
        remotes = [
            key.removeprefix('remote.').removesuffix('.promisor') for key, value in entries.items() if value == 'true'
        ]
        remote = 'origin' if 'origin' in remotes else next(iter(remotes), None)
        if remote is None:
            remote = self._config('--get', 'extensions.partialClone').strip() or None
        if remote is not None:
            version = re.search(r'git version (\d+)\.(\d+)', self.git('--version'))
            if version is None or tuple(map(int, version.groups())) < (2, 44):
                raise RuntimeError('부분 클론의 blob 사전 수신에는 Git 2.44 이상이 필요합니다.')
        return remote

    def _cat_file(self, mode, inputs):
        return subprocess.run(
            self._command('cat-file', mode),
            input=''.join(f'{item}\n' for item in inputs).encode(),
            env=os.environ | {'GIT_NO_LAZY_FETCH': '1'},
            check=True,
            capture_output=True,
        ).stdout

    def prefetch(self, items):
        """Fetch only locally missing blobs from the promisor in a single request."""
        remote = self._promisor_remote
        if remote is None:
            return
        refs = [item for item in dict.fromkeys(items) if item not in self._oids and item not in self._blobs]
        if not refs:
            return
        env = os.environ | {'GIT_NO_LAZY_FETCH': '1'}
        oids = []
        for batch in batched(refs, BLOB_BATCH_SIZE, strict=False):
            specs = [f'{sha}:{path}' for sha, path in batch]
            try:
                result = subprocess.run(
                    self._command('rev-parse', '--revs-only', '--end-of-options', *specs, '--'),
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except subprocess.CalledProcessError as exc:
                resolved = len(exc.stdout.splitlines())
                if exc.returncode == 128 and resolved < len(batch):
                    sha, path = batch[resolved]
                    raise FileNotFoundError(f'{sha[:10]}:{path}') from exc
                raise
            oids.extend(result.stdout.splitlines())
        unique = list(dict.fromkeys(oids))
        types = self._cat_file('--batch-check=%(objecttype)', unique).splitlines()
        missing = [oid for oid, kind in zip(unique, types, strict=True) if kind.endswith(b' missing')]
        if missing:
            try:
                subprocess.run(
                    self._command(
                        '-c',
                        'fetch.negotiationAlgorithm=noop',
                        'fetch',
                        remote,
                        '--no-tags',
                        '--no-write-fetch-head',
                        '--recurse-submodules=no',
                        '--filter=blob:none',
                        '--stdin',
                    ),
                    input='\n'.join(missing) + '\n',
                    env=env | {'GIT_TERMINAL_PROMPT': '0'},
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except subprocess.CalledProcessError as exc:
                raise RuntimeError(f'blob 사전 수신 실패 ({remote}, {len(missing)}개): {exc.stderr.strip()}') from exc
        self._oids.update(zip(refs, oids, strict=True))

    def show_many(self, items):
        """Return the blob texts for (commit, path) pairs, reading missing ones with batched git cat-file."""
        items = list(items)
        missing = [i for i in dict.fromkeys(items) if i not in self._blobs]
        if not missing:
            return [self._blobs[i] for i in items]
        self.prefetch(missing)
        for batch in batched(missing, BLOB_BATCH_SIZE, strict=False):
            out = self._cat_file('--batch', (self._oids.get((sha, path), f'{sha}:{path}') for sha, path in batch))
            pos = 0
            for key in batch:
                header_end = out.index(b'\n', pos)
                header = out[pos:header_end].split()
                if header[-1] == b'missing':
                    raise FileNotFoundError(f'{key[0][:10]}:{key[1]}')
                size = int(header[2])
                self._blobs[key] = out[header_end + 1 : header_end + 1 + size].decode('utf-8')
                pos = header_end + 1 + size + 1
        return [self._blobs[i] for i in items]


# ── Source parsing ─────────────────────────────────────────────────────


def front(md):
    m = re.match(r'---\n(.*?)\n---\n', md, re.S)
    if not m:
        raise ValueError('머리말(YAML)이 없습니다')
    out = {}
    for line in m.group(1).splitlines():
        if line[:1] in (' ', '-'):  # sub-items such as attachments
            continue
        k, _, v = line.partition(':')
        if v.strip():
            out[k.strip()] = v.strip().strip("'")
    return out


def clean(lines):
    out = []
    for s in lines:
        s = s.replace('**', '').replace('\\.', '.').strip()
        if s:
            out.append(s)
    return '\n'.join(out)


def split_addenda(md):
    body = md.split('\n---\n', 1)[1]
    parts = re.split(r'^## 부칙', body, maxsplit=1, flags=re.M)
    return parts[0], (parts[1] if len(parts) > 1 else '')


def parse(md):
    """Main-text articles [{no, title, text, chapter}]. chapter: chapter (and section) titles without amendment markers."""
    body, _ = split_addenda(md)
    arts, cur, chapter, section = [], None, None, None
    for line in body.splitlines():
        m = HEAD.match(line)
        if m:
            cur = {
                'no': f'제{m[1]}조' + (f'의{m[2]}' if m[2] else ''),
                'title': (m[3] or '').strip().strip('()').strip() or None,
                'lines': [],
                'chapter': ' '.join(x for x in (chapter, section) if x) or None,
            }
            arts.append(cur)
            continue
        s = SECTION.match(line)
        if s:
            if '장' in s[2].split()[0]:
                chapter, section = s[2], None
            else:
                section = s[2]
            cur = None
        elif cur is not None and not line.startswith('#'):
            cur['lines'].append(line)
    for a in arts:
        a['text'] = clean(a.pop('lines')) or None
    return arts


# ── Supplementary provision effective dates ─────────────────────────────


def months_later(start: dt.date, months: int) -> dt.date:
    """The same day ``months`` months after ``start``; when that day does not exist, the first of the next month (Civil Act Article 160: the period expires at the end of that month)."""
    y, m = divmod(start.month - 1 + months, 12)
    y, m = start.year + y, m + 1
    if start.day <= calendar.monthrange(y, m)[1]:
        return dt.date(y, m, start.day)
    return dt.date(y + (m == 12), m % 12 + 1, 1)


DATE_EXPR = re.compile(
    r'공포\s*한\s*날|공포\s*후\s*(?=\d)(?:(\d+)\s*년\s*)?(?:(\d+)\s*개월)?이\s*경과한\s*날'
    r'|(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일'
)


def date_expr(m: re.Match, promulgated: str) -> str:
    """Date expression in a supplementary provision -> YYYY-MM-DD.

    '공포 후 N년 M개월이 경과한 날' counts from the day after promulgation (first day excluded)
    (2026-04-07 + 8 months -> 2026-12-08, 2019-04-30 + 6 months -> 2019-11-01).
    """
    p = dt.date.fromisoformat(promulgated)
    if m[1] or m[2]:
        months = int(m[1] or 0) * 12 + int(m[2] or 0)
        return months_later(p + dt.timedelta(days=1), months).isoformat()
    if m[3]:
        return dt.date(int(m[3]), int(m[4]), int(m[5])).isoformat()
    return p.isoformat()


def own_addendum(md, number, with_owner=False):
    """Supplementary provision text of this version (under the `부칙… <제{number}호,…>` heading), or None (e.g. amendments by another act without one).

    ``with_owner``: (text, law name in the heading). The law name for another act's amendment such as
    '부칙(정부조직법) <…>', None for this act's own amendment.
    """
    _, addenda = split_addenda(md)
    number = str(int(number))
    heads = list(re.finditer(r'^부칙\s*(?:\(([^)]*)\))?[^\n<]*<제(\d+)호,[^>]*>', addenda, re.M))
    for i, h in enumerate(heads):
        if str(int(h[2])) == number:
            end = heads[i + 1].start() if i + 1 < len(heads) else len(addenda)
            text = addenda[h.end() : end]
            return (text, h[1]) if with_owner else text
    return (None, None) if with_owner else None


def addendum_of(md, number, latest=None):
    """(Supplementary text, the other act's name if amended by another act): from the reference-date version file (latest, with later amendments applied) if present, else from that version."""
    found = own_addendum(latest, number, with_owner=True) if latest else (None, None)
    return found if found[0] is not None else own_addendum(md, number, with_owner=True)


@dataclass
class Schedule:
    """Effective dates of one amendment: ``main`` (front-matter 시행일자) plus per-article and per-chapter dates named in the supplementary '다만'."""

    main: str
    articles: dict[str, str] = field(default_factory=dict)  # '제13조' -> date
    chapters: dict[str, str] = field(default_factory=dict)  # '제11장' -> date

    def article(self, no):
        return self.articles.get(no, self.main)

    def chapter(self, title):
        key = (title or '').split(' ')[0]
        return self.chapters.get(key, self.main)


AFTER_ADDENDUM = re.compile(r'부칙\s*$')
# '대통령령 제32516호 소득세법 시행령 일부개정령(… 포함한다) 제216조의4': an article set by that amending act or decree.
# if the name is this document it is this document's article (this amendment re-amends an article changed by an earlier one); another document means it is not a main-text article
EARLIER_AMENDMENT = re.compile(r'제\d+호\s+([^,()]*?)\s*(?:일부|전부)?(?:개정|폐지)(?:법률|령)\s*(?:\([^()]*\))?\s*$')
ANNEX = re.compile(r'별표|서식')
# effective dates without a date in the supplementary provision ('동법의 시행일', '대통령령으로 정하는 날')
UNKNOWN = '9999-12-31'
# '…의 개정규정 중 "…"에 관한 부분', '… 중 제59조제2항의 개정규정과 관련한 부분': these narrow the target article, so they are not targets
QUALIFIER = re.compile(r'\s*중\s+.*?(?:에\s*관한|[과와]\s*관련한|[과와]\s*관련된)\s*부분')
QUOTED = re.compile(r'"[^"]*"|“[^”]*”')
# where effective-date clauses split: provisos, connective endings, sentence ends, paragraphs
BOUNDARY = re.compile(
    r'(?=다만\s*,)|(?<=시행하고,)|(?<=시행하며,)|(?<=시행하되,)|(?<=시행한다\.)|(?<=같다\.)|(?=[②-⑳])'
)


def target_list(text, order, own=None):
    """'제13조, 제11장의 제목, 제103조부터 제105조까지(내지), 제110조제1호 및 …' -> ([(article, partial)], chapters, whether it is an earlier amendment's article).

    Partial means paragraphs, items or sub-items follow the article ('제110조제1호', '제116조제2항제1호ㆍ제4호').
    ``own``: this document's name (front-matter title).
    """
    arts, chapters, earlier = [], [], False
    rng = rf'(\s*(?:부터|내지)\s*{ART}(?:\s*까지)?)?'
    for m in re.finditer(rf'{ART}((?:제\d+항|제\d+호|제\d+목|[ㆍ·]제?\d+(?:항|호))*){rng}', text):
        before = text[: m.start()]
        # '부칙 제16조제21항': an article of a supplementary provision, not a main-text article
        if AFTER_ADDENDUM.search(before):
            continue
        e = EARLIER_AMENDMENT.search(before)
        if e:
            if squash(e[1]) != squash(own or ''):
                continue
            earlier = True
        a = f'제{m[1]}조' + (f'의{m[2]}' if m[2] else '')
        if m[4]:
            b = f'제{m[5]}조' + (f'의{m[6]}' if m[6] else '')
            if a not in order or b not in order:
                raise ValueError(f'부칙 범위의 조문이 본문에 없습니다: {a}~{b}')
            arts.extend((x, False) for x in order[order.index(a) : order.index(b) + 1])
        else:
            arts.append((a, bool(m[3])))
    for m in re.finditer(r'(?<![\d조])(제\d+장(?:의\d+)?)', text):
        chapters.append(m[1])
    return arts, chapters, earlier


AMEND_NOTE = re.compile(r'\s*<(?:개정|신설)[^<>]*>')


def effective_clause(addendum):
    """Only the effective-date clause of the supplementary provision.

    The whole '제1조(시행일)' article (with paragraphs) if present, else the '①(시행일)' paragraph, else everything
    before Article 2 or ②. '개정규정' in application and transitional clauses (②(적용례) …, 제2조 …) is not an
    effective date and is excluded. Markers of later amendments to the provision ('<개정 2021.12.8, …>') are not
    sentences and are removed.
    """
    m = re.search(r'제1조\s*\(시행일[^)]*\)\s*(.*?)(?=\n\s*\n\s*제2조|\Z)', addendum, re.S)
    if not m:
        m = re.search(r'①\s*\(시행일[^)]*\)\s*(.*?)(?=[②-⑳]|\Z)', addendum, re.S)
    if not m:  # untitled one-paragraph supplementary provision: up to Article 2 or ② (amendments of other acts, etc.)
        m = re.match(r'\s*(.*?)(?=\n\s*\n\s*(?:제2조|[②-⑳])|\Z)', addendum, re.S)
    text = AMEND_NOTE.sub('', m[1] if m else '')
    return re.sub(r'\s+', ' ', text).strip()


def clauses(first):
    """Effective-date clause -> [[sentence, attached numbered list]]. A numbered list (1. … 2. …) belongs to the preceding sentence that said '다음 각 호'."""
    out: list[list[str]] = []
    owner = None
    for part in (x.strip() for x in BOUNDARY.split(first)):
        if not part:
            continue
        if re.match(r'\d+\.\s', part) and owner is not None:
            owner[1] += ' ' + part
            continue
        out.append([part, ''])
        if re.search(r'다음\s*각\s*호', part):
            owner = out[-1]
    return out


def each_item(items):
    """'1. … 2. …' -> items without their numbers."""
    return [re.sub(r'^\d+\.\s*', '', x) for x in re.split(r'(?:^|\s)(?=\d+\.\s)', items.strip()) if x.strip()]


def place(sched: Schedule, placed: set, sentence, items, fm, order, named=False):
    """One sentence '○의 개정규정은 ○부터 시행' (with its numbered list): target articles and chapters before the date, the date after it (the earliest of several).

    ``named``: an item of '다음 각 호의 개정규정은 해당 호에서 정하는 날부터', read even without the word '개정규정'.
    """
    if not named and '개정규정' not in sentence:
        return
    d = DATE_EXPR.search(sentence)
    cut = min(i for i in (d.start() if d else -1, sentence.find('다음'), len(sentence)) if i >= 0)
    targets = QUOTED.sub('', QUALIFIER.sub('', sentence[:cut]))
    arts, chapters, earlier = target_list(targets, order, fm.get('제목'))
    dates = [date_expr(x, fm['공포일자']) for x in DATE_EXPR.finditer(sentence[cut:] + ' ' + items)]
    if (
        earlier and not dates
        # an earlier amendment's article without a date ('○○법 폐지법률의 시행일'): that earlier version keeps it pending
    ):
        return
    if not arts and not chapters:
        # '다만, 다음 각 호의 개정규정은 해당 호에서 정하는 날부터': each item has its own targets and date
        if items and re.search(r'다음\s*각\s*호', sentence):
            for item in each_item(items):
                place(sched, placed, item, '', fm, order, named='개정규정' in sentence)
        elif ANNEX.search(targets):  # appended tables/forms only: not in the data, so the date counts as read
            placed.update(dates)
        return
    date = min(dates) if dates else UNKNOWN
    placed.update(dates)
    # when only part of an article is named, the rest takes the main date: the date the whole article takes effect
    for a, part in arts:
        sched.articles[a] = max(sched.articles.get(a, ''), max(date, sched.main) if part else date)
    for c in chapters:
        sched.chapters[c] = max(sched.chapters.get(c, ''), date)


def schedule(md, fm, order, asof=None, latest=None) -> Schedule:
    """Effective dates of this version (amendment): front-matter `시행일자` plus per-article and per-chapter dates from '○의 개정규정은 ○부터 시행' in the effective-date clause.

    By workplace size (다음 각 호), the earliest date. When only part of an article (paragraphs, items) is
    named, the later of that date and the main date; several dates for one article give the latest (when the whole
    article takes effect).
    ``asof``: when given, fail if the clause has a date after the reference date whose article cannot be read.
    ``latest``: the reference-date version file. Later acts amend old supplementary effective dates (Income Tax Act
    No. 17757), so supplementary provisions are read from it.
    """
    sched = Schedule(main=fm['시행일자'])
    text, owner = addendum_of(md, fm['공포번호'], latest)
    # articles in another act's supplementary provision belong to that act: this act uses the heading's effective date
    if not text or owner:
        return sched
    first = effective_clause(text)
    placed: set[str] = set()  # the date of the sentence where the target article was read
    for sentence, items in clauses(first):
        if '개정규정' not in sentence:
            if '개정규정' not in items:
                continue
            # '다음 각 호의 부분은 각 호에서 정한 날부터': '○의 개정규정 …: 날짜' per item
            for item in each_item(items):
                place(sched, placed, item, '', fm, order)
            continue
        place(sched, placed, sentence, items, fm, order)
    if asof:
        known = {sched.main, *placed}
        late = {date_expr(d, fm['공포일자']) for d in DATE_EXPR.finditer(first)} - known
        if any(d > asof for d in late):
            raise ValueError(
                f'제{fm["공포번호"]}호 부칙 시행일 {sorted(late)}이 어느 조문의 것인지 읽지 못했습니다: {first[:200]}'
            )
    return sched


NOTE_ITEM = re.compile(r'^(?:\d+\.|[가-하]\.)\s')


def strip_notes(text):
    """Remove trailing `[시행일] …` note paragraphs (dates by workplace size, etc.) and the numbered lines below them; the source sometimes deletes these notes later, so they are not amendments."""
    out, skipping = [], False
    for line in (text or '').split('\n'):
        if line.startswith('[시행일]'):
            skipping = True
            continue
        if skipping and NOTE_ITEM.match(line):
            continue
        skipping = False
        out.append(line)
    return '\n'.join(out)


def squash(s):
    """Text without whitespace and `[시행일]` notes; equal values mean a source formatting change rather than an amendment."""
    return re.sub(r'\s+', '', strip_notes(s))


# another act's supplementary provision: '…시행일이 도래하지 아니한 법률을 개정한 부분은 각각 해당 법률의 시행일부터 시행한다' (searched in the text without spaces)
FOLLOWS_PENDING = re.compile(
    r'시행일이도래하지(?:아니한|않은)(?:법률|법령|대통령령|부령)[^.]*?개정한부분은각각해당(?:법률|법령|대통령령|부령)의시행일부터'
)
FULL_REVISION = re.compile(r'\((?:전부개정|제정|폐지제정)\)$')


def _full_revisions(history):
    return (i for i in reversed(range(len(history))) if FULL_REVISION.search(history[i][2]))


def _effective_histories(repo: Repo, paths, asof):
    """Check one full-revision candidate per document at a time, newest first."""
    histories = {path: [h for h in reversed(repo.history[path]) if h[1] <= asof] for path in dict.fromkeys(paths)}
    waiting = {path: _full_revisions(hist) for path, hist in histories.items()}
    while waiting:
        candidates = [(path, i) for path, revisions in waiting.items() if (i := next(revisions, None)) is not None]
        items = [(histories[path][i][0], path) for path, i in candidates]
        next_round = {}
        for (path, i), md in zip(candidates, repo.show_many(items), strict=True):
            if front(md)['시행일자'] <= asof:
                histories[path] = histories[path][i:]
            else:
                next_round[path] = waiting[path]
        waiting = next_round
    return histories


def in_force(repo: Repo, path, asof):
    """Articles in effect on the reference date [{no, title, text, chapter, eff}] and a per-version application record.

    ``eff``: the effective date of the amendment that last changed the article (title or text). Whitespace-only
    changes (source cleanup) are not amendments. When an amendment in effect changes an article that still has a
    pending amendment, it cannot be split per article: the latest text is used and flagged as mixing pending
    content (mixed). If a pending amendment re-creates a currently deleted article and another act amends it with
    '시행일이 도래하지 아니한 법률을 개정한 부분은 해당 법률의 시행일부터', that change stays pending too.
    """
    hist = _effective_histories(repo, [path], asof)[path]
    return _compose_history(path, asof, hist, repo.show_many([(sha, path) for sha, _, _ in hist]))


def _compose_history(path, asof, hist, mds):
    state: dict[str, dict] = {}
    prev: dict[str, dict] = {}
    pending: dict[str, list[str]] = {}  # articles with pending amendments -> their effective dates
    expiries: list[tuple[str, list[int], str, dict]] = []
    used = []
    order: list[str] = []
    for (sha, _, _), md in zip(hist, mds):
        fm = front(md)
        arts = {a['no']: a for a in parse(md)}
        cur_order = list(arts)
        sched = schedule(md, fm, cur_order, asof, latest=mds[-1])
        addendum, owner = addendum_of(md, fm['공포번호'], mds[-1])
        expiry_rules, expiry_unhandled = expiry_clauses(addendum) if addendum and not owner else ([], [])
        expiries.extend(
            (no, paras, until, arts[no])
            for no, paras, until in expiry_rules
            if no in arts and sched.article(no) <= asof
        )
        follows = bool(owner and FOLLOWS_PENDING.search(re.sub(r'\s+', '', addendum or '')))
        applied = 0
        waiting: list[tuple[str, str]] = []  # (article, effective date) not applied because not yet in effect
        # (article, pending date) changed again while a pending amendment remains
        mixed: list[tuple[str, list[str]]] = []
        for no in dict.fromkeys(list(prev) + cur_order):
            old, new = prev.get(no), arts.get(no)
            if old == new:
                continue
            if new is None:  # the article disappeared from the file
                if sched.article(no) > asof:
                    raise ValueError(f'{path} {no}: 시행 전에 조문이 빠지는 경우는 처리하지 않습니다')
                state.pop(no, None)
                continue
            cur = state.setdefault(no, {'no': no, 'title': None, 'text': None, 'chapter': None, 'eff': None})
            if old is None or (old['title'], old['text']) != (new['title'], new['text']):
                real = old is None or (old['title'], squash(old['text'])) != (new['title'], squash(new['text']))
                date = sched.article(no)
                if not real:  # formatting only: followed only when there is no pending amendment
                    if no not in pending:
                        cur.update(title=new['title'], text=new['text'])
                # no date in the supplementary provision: fails at the end unless a later amendment changes it again
                elif date == UNKNOWN:
                    cur.update(title=new['title'], text=new['text'], eff=sched.main, unknown=fm.get('공포번호'))
                    applied += 1
                elif date <= asof:
                    cur.pop('unknown', None)
                    deleted_now = cur['title'] is None and (cur['text'] or '').startswith('삭제')
                    if (
                        no in pending and follows and deleted_now
                        # another act's amendment that changes an article re-created by a pending amendment: takes effect together
                    ):
                        pending[no].append(max(pending[no]))
                        waiting.append((no, max(pending[no])))
                        continue
                    if no in pending:
                        cur['mixed'] = sorted(set(pending[no]))
                        mixed.append((no, cur['mixed']))
                    cur.update(title=new['title'], text=new['text'], eff=date)
                    applied += 1
                else:
                    pending.setdefault(no, []).append(date)
                    waiting.append((no, date))
            if old is None or old['chapter'] != new['chapter']:
                if sched.chapter(new['chapter']) <= asof:
                    cur['chapter'] = new['chapter']
            if cur['eff'] is None:  # new article not yet in effect
                state.pop(no)
        prev = arts
        order = cur_order
        used.append(
            {
                'commit': sha[:10],
                '공포번호': fm.get('공포번호'),
                '시행일자': fm.get('시행일자'),
                '반영': applied,
                '시행 전': len(waiting),
                'pending': waiting,
                'mixed': mixed,
                'expiry_unhandled': expiry_unhandled,
            }
        )
    unknown = {no: a['unknown'] for no, a in state.items() if a.get('unknown')}
    if unknown:
        raise ValueError(f'{path}: 시행일을 부칙에서 날짜로 읽을 수 없는 개정이 지금 본문입니다 {unknown}')
    known = [no for no in order if no in state] + [no for no in state if no not in order]
    arts = [state[no] for no in known]
    expire(arts, expiries, asof, path)
    for a in arts:
        if a.get('mixed'):
            dates = ', '.join(dotted(d) for d in a['mixed'])
            a['text'] = f'{a["text"]}\n[주의: {dates} 시행 예정인 개정 내용이 함께 들어 있음]'
    return arts, used


ADDENDUM_HEAD = re.compile(r'^부칙\s*(?:\(([^)]*)\))?[^\n<]*<제(\d+)호,[^>]*>', re.M)
ADDENDUM_ART = re.compile(r'^제(\d+)조(?:의(\d+))?\s*\(([^)]*)\)', re.M)
OVERRIDE = re.compile(
    rf'((?:{ART}(?:제\d+항|제\d+호|제\d+목|[ㆍ·]제?\d+(?:항|호))*\s*(?:,|및|ㆍ|또는)?\s*)+)(?:의\s*개정규정)?\s*에도\s*불구하고'
)
# '「다른 법」 제3조', '법 제3조', '부칙 제2조': not a main-text article of this document
OTHER_DOC = re.compile(r'(?:」|법|영|규칙|부칙)\s*$')
UNTIL = re.compile(r'(\d{4})년(?:\s*(\d{1,2})월\s*(\d{1,2})일)?(?:분)?까지')


def addendum_overrides(md, used, asof, main_nos):
    """Supplementary special-case articles [{no, title, text, chapter, eff, targets}].

    A supplementary article qualifies when it replaces a main-text article of this document (within ``main_nos``)
    with '제N조…(의 개정규정)에도 불구하고', the latest deadline in its text ('…년까지', '…년 …월 …일까지') is after
    the reference date, and its amendment is in effect on the reference date. ``used``: the version record of
    in_force (only supplementary provisions of assembled versions are considered). Supplementary provisions of
    another act ('부칙(정부조직법)') belong to that act and are excluded.
    """
    _, addenda = split_addenda(md)
    in_force_numbers = {str(int(u['공포번호'])) for u in used if u['시행일자'] <= asof}
    heads = list(ADDENDUM_HEAD.finditer(addenda))
    out = []
    for i, h in enumerate(heads):
        number = str(int(h[2]))
        if h[1] or number not in in_force_numbers:
            continue
        block = addenda[h.end() : heads[i + 1].start() if i + 1 < len(heads) else len(addenda)]
        arts = list(ADDENDUM_ART.finditer(block))
        for j, a in enumerate(arts):
            raw = block[a.end() : arts[j + 1].start() if j + 1 < len(arts) else len(block)]
            text = clean(raw.split('\n'))
            targets = [
                f'제{t[0]}조' + (f'의{t[1]}' if t[1] else '')
                for m in OVERRIDE.finditer(text)
                if not OTHER_DOC.search(text[: m.start()])
                for t in re.findall(ART, m[1])
            ]
            targets = [t for t in dict.fromkeys(targets) if t in main_nos]
            ends = [dt.date(int(y), int(mo or 12), int(d or 31)).isoformat() for y, mo, d in UNTIL.findall(text)]
            if not targets or not ends or max(ends) < asof:
                continue
            no = f'제{a[1]}조' + (f'의{a[2]}' if a[2] else '')
            eff = next(u['시행일자'] for u in used if str(int(u['공포번호'])) == number)
            out.append(
                {
                    'no': f'부칙<제{number}호>{no}',
                    'title': a[3].strip(),
                    'text': text,
                    'chapter': h[0].strip(),
                    'eff': eff,
                    'targets': targets,
                }
            )
    return out


def dotted(date):
    """'2027-01-01' -> '2027.1.1.' (source date notation)."""
    y, m, d = (int(x) for x in date.split('-'))
    return f'{y}.{m}.{d}.'


EXPIRY_PREDICATE = r'효력을\s*(?:가진다|갖는다)'
AMENDED_PROVISION = r'(.+?)의\s*개정\s*규정은\s*'
EXPIRY_END = rf'까지\s*(?:그\s*)?{EXPIRY_PREDICATE}\.?'
EXPIRY = re.compile(rf'{AMENDED_PROVISION}(\d{{4}})년\s*(\d{{1,2}})월\s*(\d{{1,2}})일\s*{EXPIRY_END}')
EXPIRY_NOTICE = re.compile(rf'{AMENDED_PROVISION}.+?{EXPIRY_END}')
EXPIRY_TARGET = re.compile(r'(제\d+조(?:의\d+)?)(.*?)(?=제\d+조|$)')
EXPIRY_SUFFIX = re.compile(r'(?:\s|[,ㆍ·]|및|또는|와|과|같은\s*조|제\d+항)*')
EXPIRY_COMPLEX_TARGET = re.compile(r'「|부칙\s*제\d+조|(?:부터|내지)\s*제\d+조')
PARA = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'


def expiry_clauses(addendum):
    """Read fixed dates for article and paragraph targets, and retain unhandled statements for review."""
    rules, unhandled = [], []
    headings = list(ADDENDUM_ART.finditer(addendum))
    for i, heading in enumerate(headings):
        apply_rules = '유효기간' in heading[3]
        end = headings[i + 1].start() if i + 1 < len(headings) else len(addendum)
        body = addendum[heading.end() : end]
        if '효력을' not in body:
            continue
        body = AMEND_NOTE.sub('', body).strip()
        no = f'제{heading[1]}조' + (f'의{heading[2]}' if heading[2] else '')
        for paragraph in re.split(rf'(?m)(?=^[ \t]*[{PARA}])', body):
            for sentence in re.split(r'(?<=\.)\s+', ' '.join(paragraph.split())):
                if not re.search(EXPIRY_PREDICATE, sentence):
                    continue
                statement = sentence.lstrip(PARA + ' ')
                if not apply_rules:
                    if EXPIRY_NOTICE.fullmatch(statement):
                        unhandled.append(f'{no} {sentence}')
                    continue
                parsed = EXPIRY.fullmatch(statement)
                targets = expiry_targets(parsed[1]) if parsed else []
                if not targets or any(paras is None for _, paras in targets):
                    unhandled.append(f'{no} {sentence}')
                if parsed and targets:
                    date = dt.date(int(parsed[2]), int(parsed[3]), int(parsed[4])).isoformat()
                    rules.extend((no, paras, date) for no, paras in targets if paras is not None)
    return rules, unhandled


def expiry_targets(text):
    """Match article and paragraph targets without treating a qualified reference as a whole article."""
    targets = re.sub(r'\([^()]*\)', '()', text.strip())
    if not EXPIRY_TARGET.match(targets) or EXPIRY_COMPLEX_TARGET.search(targets):
        return []
    return [
        (no, [int(n) for n in re.findall(r'제(\d+)항', suffix)] if EXPIRY_SUFFIX.fullmatch(suffix) else None)
        for no, suffix in EXPIRY_TARGET.findall(targets)
    ]


def expiry_notices(versions):
    """Format unhandled expiry statements with their source document and amendment number."""
    return [
        f'{v["doc"]} 제{int(v["공포번호"])}호 {statement}'
        for v in versions
        for statement in v.get('expiry_unhandled', ())
    ]


def paragraph_span(lines, number):
    if not 1 <= number <= len(PARA):
        return None
    starts = [i for i, line in enumerate(lines) if line.startswith(PARA[number - 1])]
    if len(starts) != 1:
        return None
    start = starts[0]
    end = next((i for i in range(start + 1, len(lines)) if lines[i] and lines[i][0] in PARA), len(lines))
    return start, end


def expire(arts, expiries, asof, path):
    """Apply elapsed expiry clauses by matching article titles or the text of individual paragraphs."""
    by_no = {a['no']: a for a in arts}
    current_text = {a['no']: a['text'] for a in arts}
    for no, paras, date, amended in expiries:
        if date >= asof or no not in by_no:
            continue
        a = by_no[no]
        if not paras:
            if a.get('title') == amended.get('title'):
                a['expired'] = True
            continue
        lines = (current_text[no] or '').splitlines()
        original = (amended['text'] or '').splitlines()
        marked = (a['text'] or '').splitlines()
        for k in paras:
            declared = paragraph_span(original, k)
            if declared is None:
                raise ValueError(f'{path} {no}: 유효기간이 끝난 제{k}항을 개정 본문에서 찾지 못했습니다')
            if (span := paragraph_span(lines, k)) is None:
                continue
            start, end = span
            if squash('\n'.join(lines[start:end])) == squash('\n'.join(original[slice(*declared)])):
                marked[end - 1] += f' [실효: {dotted(date)}까지 유효]'
        a['text'] = '\n'.join(marked) or None


def commits_since(repo: Repo, ref, paths):
    """Commits that changed document files after ``ref`` (the manifest's source.ref): [{doc, sha, date (promulgation date), subject, 공포번호, 시행일자}], oldest first.

    None when there is no ref or it is not in the clone (commit dates are promulgation dates, so dates cannot tell
    what arrived later).
    """
    if not ref:
        return None
    try:
        repo.git('cat-file', '-e', f'{ref}^{{commit}}')
    except subprocess.CalledProcessError:
        return None
    docs = {path: doc for doc, path in paths.items()}
    out = repo.git(
        'log', '--reverse', '--format=@%H %ad %s', '--date=short', '--name-only', f'{ref}..HEAD', '--', *docs
    )
    changes, cur = [], None
    for line in out.splitlines():
        if line.startswith('@'):
            sha, date, subject = line[1:].split(' ', 2)
            cur = (sha, date, subject)
        elif line.strip() in docs and cur:
            changes.append((line.strip(), *cur))
    found = []
    mds = repo.show_many([(sha, path) for path, sha, _, _ in changes])
    for (path, sha, date, subject), md in zip(changes, mds, strict=True):
        fm = front(md)
        found.append(
            {
                'doc': docs[path],
                'sha': sha,
                'date': date,
                'subject': subject,
                '공포번호': str(int(fm.get('공포번호', '0'))),
                '시행일자': fm.get('시행일자'),
            }
        )
    return found


# ── Article references (the user's script as is) ───────────────────────

# connective phrases after a reference (within them the previous reference's law carries over)
GLUE = re.compile(
    r'^(?:\([^()]*\)|\s|[,ㆍ·]|및|또는|이나|부터|까지|의|규정|제\d+항|제\d+호|제\d+목|'
    r'같은\s*조|같은\s*항|단서|본문|전단|후단|각\s*호|외의|부분|[가-하]목|\(|\))*$'
)
ANCHOR = re.compile(
    r'(「([^」]+)」|같은\s*법(?:\s*(시행령|시행규칙))?|(?<![가-힣])이\s*(?:법|영|규칙)|(?<![가-힣])영|(?<![가-힣])법)'
    r'\s*(?:\(이하[^()]*\))?\s*$'
)
# even without an anchor, when the word right before is another law's name (abbreviation) it is an external law, e.g. '고용산재보험료징수법 시행령 제10조'
OTHER_NAME = re.compile(r'(?<![가-힣])[가-힣]+(?:법|령|규칙)(?:\s+(?:시행령|시행규칙))?\s*$')
SUB = re.compile(r'(?:제\d+항|제\d+호|제\d+목)+')


def refs(text, own, upper, names):
    """Article references in text as a list of (document name, article number, range start).

    ``own`` = this document, ``upper`` = {'법': .., '영': ..}. For '제A조부터 제B조까지', B's range start is A.
    """
    out, prev, prev_end, last_named = [], None, None, None
    for m in re.finditer(ART, text or ''):
        no = f'제{m[1]}조' + (f'의{m[2]}' if m[2] else '')
        before = text[max(0, m.start() - 80) : m.start()]
        a = ANCHOR.search(before)
        doc = None
        if a:
            tok = a[1]
            if a[2]:
                key = re.sub(r'\s+', '', a[2])
                doc = names.get(key, '__external__')
                last_named = doc
            elif tok.startswith('같은'):
                base = last_named or '__external__'
                doc = (
                    base
                    if not a[3] or base == '__external__'
                    else names.get(re.sub(r'\s+', '', f'{base}{a[3]}'), '__external__')
                )
            elif re.fullmatch(r'이\s*(법|영|규칙)', tok):
                doc = own
            elif tok in upper:
                doc = upper[tok]
            else:
                doc = '__external__'  # unexpected anchors such as '법 제N조' in a law's text
        gap = text[prev_end : m.start()] if prev_end is not None else None
        # '…법 부칙 제2조제1항': an article of another act's supplementary provision
        if doc is None and AFTER_ADDENDUM.search(before):
            doc = '__external__'
        if doc is None:
            if gap is not None and prev and GLUE.match(gap):
                doc = prev[0]
            elif OTHER_NAME.search(before):
                doc = '__external__'
            else:
                doc = own
        start = prev[1] if (prev and prev[0] == doc and gap is not None and re.fullmatch(r'\s*부터\s*', gap)) else None
        out.append((doc, no, start))
        prev, prev_end = (doc, no), m.end()
        sub = SUB.match(text, m.end())
        if sub:
            prev_end = sub.end()
    return out


def expand(doc_refs, order):
    """(document, article, range start) -> list of article IDs; ranges expand in the document's article order."""
    ids = []
    for doc, no, start in doc_refs:
        aid = f'{doc} {no}'
        if start and doc in order and f'{doc} {start}' in order[doc] and aid in order[doc]:
            seq = order[doc]
            i, j = seq.index(f'{doc} {start}'), seq.index(aid)
            ids.extend(seq[i + 1 : j + 1])
        else:
            ids.append(aid)
    return ids


def join(ids):
    ids = list(dict.fromkeys(ids))
    return '|'.join(ids) if ids else None


def doc_name(law, kind):
    return law if kind == '법률' else f'{law} {kind}'


def doc_names(doc_list=None):
    """Name without spaces -> document name (resolves 「…」 references to documents)."""
    pairs = [(law, kind) for law, kind, _ in doc_list] if doc_list else doc_order()
    return {re.sub(r'\s+', '', doc_name(law, k)): doc_name(law, k) for law, k in pairs}


def find_files(repo: Repo, asof, doc_list=None):
    """Document name -> file path: in the law folder, the file whose front-matter title in the reference-date version is the document name and whose version is not a repeal commit.

    (For example, 법률.md in the Labor Standards Act folder is the old act ended by the 1997 '(폐지)' commit and
    법률(법률).md is current; both front matters say '시행'.) Each document to generate must match exactly one file.
    """
    kinds_of: dict[str, list[str]] = {}
    for law, kind, _ in doc_list or docs(None):
        kinds_of.setdefault(law, []).append(kind)
    scope_folders = {entry.name: entry.folder for entry in law_scope.load_law_scope()}
    folders = {law: f'kr/{scope_folders.get(law, law.replace(" ", ""))}/' for law in kinds_of}
    candidates = {}
    for law, folder in folders.items():
        files = [f for f in repo.git('ls-tree', '--name-only', 'HEAD', folder).splitlines() if f.endswith('.md')]
        if files:
            repo.load_history(files)
        candidates[law] = []
        for path in files:
            latest = next((h for h in repo.history.get(path, []) if h[1] <= asof), None)
            if latest and not latest[2].endswith('(폐지)'):
                candidates[law].append((latest[0], path))
    items = list(dict.fromkeys(item for matches in candidates.values() for item in matches))
    titles = {
        item: front(md).get('제목', '').replace(' ', '') for item, md in zip(items, repo.show_many(items), strict=True)
    }
    paths = {}
    for law, kinds in kinds_of.items():
        for kind in kinds:
            doc = doc_name(law, kind)
            found = [path for sha, path in candidates[law] if titles[(sha, path)] == doc.replace(' ', '')]
            if len(found) != 1:
                raise ValueError(f'{doc}: 시행 중인 파일이 하나가 아닙니다 ({found or "없음"}, 폴더 {folders[law]})')
            paths[doc] = found[0]
    return paths


# ── Article rows ───────────────────────────────────────────────────────


def load_scope(path):
    """Scope list CSV (law, kind, article_no columns) -> {(law, kind): {article numbers}} for documents with only some articles."""
    df = pd.read_csv(path, encoding='utf-8-sig', dtype=str, keep_default_na=False)
    scope: dict[tuple[str, str], set[str]] = {}
    for law, kind, no in df[['law', 'kind', 'article_no']].itertuples(index=False):
        scope.setdefault((law, kind), set()).add(no)
    if Path(path).resolve() == TAX_SCOPE.resolve():
        registered = {entry.name for entry in law_scope.load_law_scope()}
        if missing := {law for law, _ in scope} - registered:
            raise ValueError(f'조문 범위 목록의 법령이 공통 범위에 없습니다: {", ".join(sorted(missing))}')
    return scope


def v4_laws():
    """Keep the default v4 corpus independent of subsequent v5 scope changes."""
    baseline = manifest.load(V4_ARTICLES)
    if not baseline or not baseline.get('articles_by_law'):
        raise ValueError('v4 매니페스트에 법령 범위가 없습니다.')
    return baseline['articles_by_law'].keys()


def doc_order(scope=None):
    """Whole laws in the shared scope order, declared decrees by law name, decree before rule.

    The order is fixed because article embeddings (fp16 values depend on which documents share a batch) and saved
    experiment outputs (data/decree_exp, candidate number = row index) depend on it.
    """
    entries = law_scope.load_law_scope()
    if scope is None:
        included = set(v4_laws())
        if missing := included - {entry.name for entry in entries}:
            raise ValueError(f'v4 매니페스트의 법령이 공통 범위에 없습니다: {", ".join(sorted(missing))}')
    else:
        partial = {law for law, _ in scope}
        included = {entry.name for entry in entries} - partial
    full = {entry.name: entry.decrees for entry in entries if entry.name in included}
    return [(law, '법률') for law in full] + [
        (law, kind) for law in sorted(full) for kind in KINDS[1:] if kind in full[law]
    ]


def docs(scope):
    """[(law, kind, scope)]: documents to build and their row order. Scope-list documents follow the whole-law documents.

    Laws in the scope list keep the list order; decrees go by law name, decree before rule.
    """
    out = [(law, kind, None) for law, kind in doc_order(scope)]
    if not scope:
        return out
    laws = list(dict.fromkeys(law for law, _ in scope))
    order = [(law, '법률') for law in laws] + [(law, k) for law in sorted(laws) for k in KINDS if k != '법률']
    return out + [(law, kind, scope[(law, kind)]) for law, kind in order if (law, kind) in scope]


def build_rows(repo: Repo, paths, asof, doc_list=None):
    """Article rows and version records. Each document lists main-text articles followed by the supplementary special-case articles that replace them (addendum_overrides).

    Documents with a scope include only in-scope articles and their supplementary special cases.
    """
    rows, versions = [], []
    doc_list = list(doc_list or docs(None))
    histories = _effective_histories(repo, (paths[doc_name(law, kind)] for law, kind, _ in doc_list), asof)
    repo.prefetch((sha, path) for path, hist in histories.items() for sha, _, _ in hist)
    for law, kind, scope in doc_list:
        doc = doc_name(law, kind)
        path = paths[doc]
        hist = histories[path]
        mds = repo.show_many([(sha, path) for sha, _, _ in hist])
        arts, used = _compose_history(path, asof, hist, mds)
        if scope is not None:
            missing = scope - {a['no'] for a in arts}
            if missing:
                raise ValueError(f'{doc}: 범위 목록의 조문이 없습니다 {sorted(missing)}')
            arts = [a for a in arts if a['no'] in scope]
        arts += addendum_overrides(mds[-1], used, asof, {a['no'] for a in arts})
        for a in arts:
            text = a['text']
            deleted = a.get('expired') or (a['title'] is None and (text is None or text.startswith('삭제')))
            rows.append(
                {
                    'law': doc,
                    'article_id': f'{doc} {a["no"]}',
                    'article_no': a['no'],
                    'title': a['title'],
                    'chapter': a['chapter'],
                    'deleted': int(bool(deleted)),
                    'text': text,
                    'effective_date': a['eff'],
                    'kind': kind,
                    'parent_law': law,
                }
            )
        versions += [{'doc': doc, 'kind': kind, 'path': paths[doc], **u} for u in used]
    if len({r['article_id'] for r in rows}) != len(rows):
        raise ValueError('조문 ID가 겹칩니다')
    return rows, versions


def link(rows, names=None):
    """related_ids, parent_ids, child_ids. Stats: counts of references to missing articles and to other laws' articles (not included)."""
    names = names or doc_names()
    order: dict[str, list[str]] = {}
    for r in rows:
        order.setdefault(r['law'], []).append(r['article_id'])
    known = {r['article_id'] for r in rows}
    alive = {r['article_id'] for r in rows if not r['deleted']}
    dangling, cross = [], 0
    for r in rows:
        law = r['parent_law']
        upper = {'법률': {}, '시행령': {'법': law}, '시행규칙': {'법': law, '영': f'{law} 시행령'}}[r['kind']]
        same, up = [], []
        for aid in expand([x for x in refs(r['text'], r['law'], upper, names) if x[0] != '__external__'], order):
            doc = aid.rsplit(' ', 1)[0]
            if aid not in known:
                dangling.append((r['article_id'], aid))
            elif aid not in alive:
                continue
            elif doc == r['law']:
                if aid != r['article_id']:
                    same.append(aid)
            elif doc in upper.values():
                up.append(aid)
            else:
                # another labor law (e.g. Enforcement Decree of the Labor Standards Act -> 「남녀고용평등법」)
                cross += 1
        r['related_ids'], r['parent_ids'] = join(same), join(up)
    child: dict[str, list[str]] = {}
    for r in rows:
        if not r['deleted']:
            for p in (r['parent_ids'] or '').split('|'):
                if p:
                    child.setdefault(p, []).append(r['article_id'])
    for r in rows:
        r['child_ids'] = join(child.get(r['article_id'], []))
    return {'dangling': dangling, 'cross': cross}


# ── Run ────────────────────────────────────────────────────────────────


def to_csv_bytes(df: pd.DataFrame) -> bytes:
    buf = io.StringIO()
    df.to_csv(buf, index=False, lineterminator='\n')
    return ('\ufeff' + buf.getvalue()).encode('utf-8')


def build(repo_path, asof, scope=None, version='v4'):
    """Return {file name: bytes}, version list and stats without writing. ``scope``: result of load_scope() (documents with only some articles); ``version``: file name."""
    repo = Repo(repo_path)
    doc_list = docs(scope)
    paths = find_files(repo, asof, doc_list)
    rows, versions = build_rows(repo, paths, asof, doc_list)
    stats = link(rows, doc_names(doc_list))
    df = pd.DataFrame(rows, columns=DECREE_COLS)
    law = df[df['kind'] == '법률']
    law_csv, decree_csv = csv_names(version)
    files = {law_csv: to_csv_bytes(law[LAW_COLS]), decree_csv: to_csv_bytes(df)}
    return files, versions, {**stats, 'head': repo.head(), 'law_rows': len(law), 'decree_rows': len(df), 'paths': paths}


def first_diff(a: bytes, b: bytes):
    la, lb = a.split(b'\n'), b.split(b'\n')
    for i, (x, y) in enumerate(zip(la, lb), 1):
        if x != y:
            return i, x.decode('utf-8', 'replace')[:200], y.decode('utf-8', 'replace')[:200]
    return min(len(la), len(lb)) + 1, '(끝)', '(끝)'


def main(argv=None):
    p = argparse.ArgumentParser(description='Legalize KR → 조문 CSV (법률, 법률+하위법령)')
    p.add_argument('--repo', required=True, help='legalize-kr 저장소 (부분 클론은 Git 2.44 이상 필요)')
    p.add_argument('--asof', required=True, help='기준일 YYYY-MM-DD: 이 날 시행 중인 조문')
    p.add_argument('--out-dir', required=True, type=Path)
    p.add_argument('--check', action='store_true', help='쓰지 않고 out-dir의 기존 파일과 바이트 비교')
    p.add_argument(
        '--scope', type=Path, help='범위 목록 CSV (law·kind·article_no): 목록 법령의 선택 조문을 전체 법령 문서 뒤에'
    )
    p.add_argument('--version', default='v4', help='데이터 버전: 파일 이름 articles_<버전>.csv (기본 v4)')
    a = p.parse_args(argv)
    dt.date.fromisoformat(a.asof)

    files, versions, stats = build(a.repo, a.asof, load_scope(a.scope) if a.scope else None, a.version)
    print(f'[원문] legalize-kr HEAD {stats["head"]} · 기준일 {a.asof}')
    print(f'[조문] 법률 {stats["law_rows"]}행 · 법률+하위법령 {stats["decree_rows"]}행')
    print(f'[연계] 없는 조문 참조 {len(stats["dangling"])}건 · 다른 법령 참조 {stats["cross"]}건 제외')
    last: dict[str, dict] = {}
    for v in versions:
        last[v['doc']] = v
        if v['시행 전']:
            print(
                f'[시행 전] {v["doc"]} {v["commit"]} 제{v["공포번호"]}호 (시행 {v["시행일자"]}) 조문 {v["시행 전"]}개 제외'
            )
        for no, dates in v['mixed']:
            print(
                f'[시행 전 포함] {v["doc"]} {no}: 제{v["공포번호"]}호가 시행 전({", ".join(dates)}) 개정이 남은 본문을 다시 바꿈'
            )
    for notice in expiry_notices(versions):
        print(f'[유효기간 판정 보류] {notice}')
    for doc, v in last.items():
        print(f'[버전] {doc} 마지막 {v["commit"]} 제{v["공포번호"]}호 · {stats["paths"][doc]}')

    if a.check:
        bad = 0
        for fname, data in files.items():
            old = (a.out_dir / fname).read_bytes() if (a.out_dir / fname).is_file() else b''
            if old == data:
                print(f'[일치] {fname} ({len(data):,} bytes)')
            else:
                bad += 1
                line, mine, theirs = first_diff(data, old)
                print(f'[다름] {fname} {line}번째 줄\n  생성: {mine}\n  기존: {theirs}')
        return 1 if bad else 0

    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fname, data in files.items():
        (a.out_dir / fname).write_bytes(data)
        print(f'[저장] {a.out_dir / fname}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
