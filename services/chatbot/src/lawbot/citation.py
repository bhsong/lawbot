"""Article keys, citation parsing, citation checks and refusal detection.

Shared by the web app display and eval_v4 scoring. It does not import the web server (fastapi) because
evaluation uses it too; tests/test_citation.py enforces this. Retrieved hit dicts are used as is: the web app
builds the article key as law + ' ' + article_id. The evaluation tools' refusal.is_refusal ('확인할 수 없' in
【결론】) is used by keyword scoring and the v1 record reproduction tests.
"""

import re
from dataclasses import dataclass

from lawbot.hits import Hit

SUB_LAWS = ('시행령', '시행규칙')  # after a law name it is part of the name ('근로기준법 시행령')


def norm(s: str) -> str:
    """Normalize for comparison: unify middle dots and drop thousands separators and spaces between digits.

    Same rule as score_answers keyword scoring.
    """
    s = str(s)
    s = s.replace('ㆍ', '·').replace('・', '·')
    s = re.sub(r'(?<=\d),(?=\d{3})', '', s)
    s = re.sub(r'\s+', '', s)
    return s


def conclusion_part(answer: str) -> str:
    """Return the 【결론】 section, or the first 150 characters when the marker is missing."""
    a = str(answer)
    m = re.search(r'【결론】(.*?)(?=【|$)', a, re.S)
    return m.group(1) if m else a[:150]


# law names whose abbreviations count as citations (spaces and middle dots are normalized by norm)
LAW_ALIASES = {
    '근로기준법': ('근로기준법',),
    '근로자퇴직급여 보장법': ('근로자퇴직급여 보장법', '근로자퇴직급여보장법', '퇴직급여법'),
    '최저임금법': ('최저임금법',),
    '남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률': (
        '남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률',
        '남녀고용평등법',
        '고평법',
    ),
    '기간제 및 단시간근로자 보호 등에 관한 법률': ('기간제 및 단시간근로자 보호 등에 관한 법률', '기간제법'),
    '파견근로자 보호 등에 관한 법률': ('파견근로자 보호 등에 관한 법률', '파견법'),
    '임금채권보장법': ('임금채권보장법',),
    # v5 tax and insurance: all of the Income Tax Act plus selected articles of the other laws
    '소득세법': ('소득세법',),
    '조세특례제한법': ('조세특례제한법', '조특법'),
    '지방세법': ('지방세법',),
    '국세기본법': ('국세기본법',),
    '농어촌특별세법': ('농어촌특별세법', '농특세법'),
    '국민연금법': ('국민연금법',),
    '국민건강보험법': ('국민건강보험법', '건강보험법'),
    '노인장기요양보험법': ('노인장기요양보험법', '장기요양보험법'),
    '고용보험법': ('고용보험법',),
    '고용보험 및 산업재해보상보험의 보험료징수 등에 관한 법률': (
        '고용보험 및 산업재해보상보험의 보험료징수 등에 관한 법률',
        '보험료징수법',
        '고용산재보험료징수법',
    ),
}

# Refusal detection: the v1 rule ('확인할 수 없' in 【결론】) only catches the 4B training wording. The untuned 27B
# says the same thing differently, so phrases meaning "no basis or answer" are checked too (no new refusals on the 200 in-scope questions)
REFUSAL = re.compile(
    r'확인할 수 없|근거를 찾을 수 없|근거를 찾지 못|근거가 (?:없|되지 않|포함되어 있지 않)|포함되어 있지 않'
    r'|답변할 수 없|답변드릴 수 없|답할 수 없|판단할 수 없'
)

# Hedge sentences: a limit added after an answer, such as '다만, 제공된 조문에는 … 확인할 수 없습니다', is not a refusal
# (1 of the 9 false refusals on the 200 val questions; test, out-of-scope and no-gold-context results are unchanged)
SENTENCE = re.compile(r'(?<=[.!?])\s+|\n+')
CAVEAT = re.compile(r'\s*(?:다만|단,)')


def refused(answer):
    """Return True when the conclusion (or first 150 characters) says there is no basis or answer.

    Hedge sentences starting with '다만' or '단,' are removed first.
    """
    return any(REFUSAL.search(s) for s in SENTENCE.split(conclusion_part(answer)) if not CAVEAT.match(s))


# ---- Article keys ----
def key(law, no):
    return f'{law} {no}'


def hit_law(h: Hit) -> str:
    return h['law']


def hit_key(h: Hit) -> str:
    """Hit dict -> '근로기준법 제26조' (same format as eval_v4 gold articles)."""
    return key(hit_law(h), h['article_id'])


def article_keys(retriever):
    """Return ``{(law, '제N조')}`` for every article of a retriever (local Retriever or RemoteRetriever).

    Deleted articles are not in the retriever. With decrees enabled, the 397 decree articles are
    included too (law '근로기준법 시행령').
    """
    return set(zip(map(str, retriever.laws), map(str, retriever.ids)))


# ---- Citation parsing ----
_ALIAS = sorted(((norm(a), law) for law, al in LAW_ALIASES.items() for a in al), key=lambda x: -len(x[0]))
_TOKEN = re.compile(
    '(?P<law>' + '|'.join(re.escape(a) for a, _ in _ALIAS) + ')(?P<sub>' + '|'.join(SUB_LAWS) + ')?'
    r'|(?P<add>부칙(?:[<(（\[]?(?P<num>제\d+호)[>)）\]]?)?)?(?P<no>제\d+조(?:의\d+)?)'
)


def article_no(m: re.Match) -> str:
    """Return '제26조', or '부칙<제20903호>제4조' for supplementary special cases (data article_no format).

    A '부칙 제4조' without a promulgation number becomes '부칙제4조' so it does not mix with main-text Article 4.
    """
    if not m['add']:
        return m['no']
    return f'부칙<{m["num"]}>{m["no"]}' if m['num'] else f'부칙{m["no"]}'


def cite_section(answer):
    """Return the 【근거 조문】 section, or the whole answer when the marker is missing."""
    m = re.search(r'【근거 조문】(.*?)(?=【|$)', str(answer), re.S)
    return m.group(1) if m else str(answer)


def parse(text):
    """Return cited (law, '제N조') pairs in order of appearance, without duplicates.

    Supplementary special cases are (law, '부칙<제N호>제M조'). Numbers written without a law name inherit the
    preceding law ('근로기준법 제26조, 제27조' -> both 근로기준법); with no law name before them at all they are
    (None, number). '근로기준법 시행령 제5조' is ('근로기준법 시행령', '제5조'), distinct from the law article with
    the same number. The refusal form ('해당 없음 (제공된 조문: …)') gives an empty list.
    """
    if str(text).strip().startswith('해당 없음'):
        return []
    alias = dict(_ALIAS)
    law, out = None, []
    for m in _TOKEN.finditer(norm(text)):
        if m['law']:
            law = alias[m['law']] + (' ' + m['sub'] if m['sub'] else '')
        else:
            no = article_no(m)
            if (law, no) not in out:
                out.append((law, no))
    return out


def citations(answer):
    """Return cited (law, '제N조') pairs from the answer's 【근거 조문】 (or the whole answer if missing)."""
    return parse(cite_section(answer))


# ---- Citation checks ----
OK, OUTSIDE, WRONG_LAW, NONEXISTENT, AMBIGUOUS = 'ok', 'outside', 'wrong_law', 'nonexistent', 'ambiguous'


def check(cites, hits: list[Hit], articles=None):
    """Return (law, '제N조', verdict, matching hit dict or None) for each citation.

    Verdicts, first match wins:
      ok         : in the retrieved hits given to the answer. Without a law name, only when exactly one hit has that number
      ambiguous  : no law name, and the number appears in several laws among the hits (or all articles if none)
      wrong_law  : a different law's article with the same number is among the hits (law confused)
      outside    : exists among all articles but not among the hits
      nonexistent: not among all articles (deleted articles included). "All articles" follows the retriever:
                   with decrees off there are 415 law articles, so decree citations are nonexistent; with
                   decrees on there are 812, so ('근로기준법 시행령', '제2조') outside the context is outside
    ``articles``: all articles ``{(law, '제N조')}`` (article_keys). With None, existence is unknown, so anything
    outside the hits is outside. Decree dicts attached to ``hits`` (law '근로기준법 시행령') follow the same rules.
    """
    by_key = {(hit_law(h), h['article_id']): h for h in hits}
    out = []
    for law, no in cites:
        same_no = [h for (l, a), h in by_key.items() if a == no]
        if law is None:
            if len(same_no) == 1:
                verdict, h = OK, same_no[0]
            elif same_no or (articles is not None and len({l for l, a in articles if a == no}) > 1):
                verdict, h = AMBIGUOUS, None
            elif articles is not None and not any(a == no for _, a in articles):
                verdict, h = NONEXISTENT, None
            else:
                verdict, h = OUTSIDE, None
        elif (law, no) in by_key:
            verdict, h = OK, by_key[(law, no)]
        elif same_no:
            verdict, h = WRONG_LAW, None
        elif articles is not None and (law, no) not in articles:
            verdict, h = NONEXISTENT, None
        else:
            verdict, h = OUTSIDE, None
        out.append((law, no, verdict, h))
    return out


@dataclass(frozen=True)
class CitationSpan:
    """One citation occurrence, with a half-open span in the original text."""

    start: int
    end: int
    law: str | None
    article_id: str
    verdict: str
    hit: Hit | None
    attribution: str


_SPAN_ALIASES = dict(_ALIAS)
_KNOWN_NAME = '|'.join(r'[ \t]*'.join('[ㆍ·・]' if ch == '·' else re.escape(ch) for ch in alias) for alias, _ in _ALIAS)
_LONG_NAME = r'[가-힣0-9ㆍ·・]+(?:[ \t]+[가-힣0-9ㆍ·・]+){0,16}?[ \t]*에[ \t]*(?:관한|따른)[ \t]*법률'
_SUB = r'시행령|시행규칙'
_SUBS = rf'(?:{_SUB})(?:[ \t]*[·ㆍ・/][ \t]*(?:{_SUB}))*'
_PARTICLE = r'에서는|에서|으로는|으로|에는|에|은|는|이|가|을|를|의|과|와|도'
_NAME_END = rf'(?:(?:{_PARTICLE})?(?![가-힣])|(?={_SUBS}|제\s*\d|부칙))'
_KNOWN = re.compile(rf'(?<![가-힣])(?:{_KNOWN_NAME})(?={_NAME_END})')
_LAW_SUFFIX = re.compile(rf'(?:[ \t]*(?P<sub>{_SUBS}))?(?:{_PARTICLE})?(?=[^가-힣]|제\s*\d|부칙|$)')
_RELATIVE = re.compile(rf'(?<![가-힣])(?:(?:같은[ \t]*법|동법|법)(?:[ \t]*(?P<sub>{_SUBS}))?|(?P<only>{_SUBS}))\s*$')
_PART = r'(?:제\s*\d+\s*[항호목](?:\s*의\s*\d+)?|[가-하]목)'
_ADDENDUM_NOTE = r'(?:\([^()\n]{0,50}\)|（[^（）\n]{0,50}）|<[^<>\n]{0,50}>|\[[^\[\]\n]{0,50}\])'
_ADDENDUM = rf'부칙(?:\s*{_ADDENDUM_NOTE}|[^.!?。！？\n]{{0,50}}?)'
_ARTICLE_HEAD = r'제\s*\d+\s*조'
_OTHER = re.compile(
    rf'(?<![가-힣])(?:{_LONG_NAME}(?={_NAME_END})'
    rf'|[가-힣0-9ㆍ·・]+?(?:법률|법|조례)(?=(?:{_PARTICLE})?\s*(?:'
    rf'(?:{_SUBS})(?={_NAME_END})|(?:{_ADDENDUM}\s*)?{_ARTICLE_HEAD})))'
)
# Nearby article numbers also occur after ordinary nouns and statute categories.
_NON_NAMES = frozenset('동법 같은법 방법 적법 위법 불법 편법 문법 해법 용법 수법 기법 세법 과세법 노동법'.split())
_NUMBER = re.compile(
    rf'(?:(?P<add>{_ADDENDUM})\s*)?(?P<no>{_ARTICLE_HEAD}(?:\s*의\s*\d+)?)'
    rf'(?:\s*{_PART})*(?:\s*[·ㆍ・,]\s*{_PART}(?:\s*{_PART})*)*'
)
_GAZETTE_NO = re.compile(r'부칙(?:제(\d+)호|\(제(\d+)호\)|<제(\d+)호>|\[제(\d+)호\]|（제(\d+)호）)')
_SENTENCE_END = re.compile(r'[!?。！？]+|(?<!\d)\.+|\.+(?!\d)')
_LINES = re.compile(r'\r\n|\r|\n')
_PARENT = re.compile(rf' (?:{_SUB})$')
_QUOTES = {'「': '」', '『': '』'}
_QUOTED_NAME = re.compile(r'「(?P<corner>[^」\n]+(?:법률|법|조례))」|『(?P<double>[^』\n]+(?:법률|법|조례))』')


@dataclass(frozen=True)
class _LawMention:
    start: int
    end: int
    names: tuple[str, ...]


def _with_subs(laws: tuple[str, ...], subs: str | None) -> tuple[str, ...]:
    if not subs:
        return laws
    return tuple(dict.fromkeys(f'{_PARENT.sub("", law)} {sub}' for law in laws for sub in re.findall(_SUB, subs)))


def _law_mentions(text: str) -> list[_LawMention]:
    known = list(_KNOWN.finditer(text))
    # A complete registered name wins over an overlapping long generic match.
    known_ends = {m.end() for m in known}
    other = (m for m in _OTHER.finditer(text) if m.end() not in known_ends and m[0] not in _NON_NAMES)
    out = []
    for token in sorted([*known, *other, *_QUOTED_NAME.finditer(text)], key=lambda m: m.start()):
        start, end = token.span()
        if out and start < out[-1].end:
            continue
        name = (token['corner'] or token['double']) if token.re is _QUOTED_NAME else token[0]
        name = _SPAN_ALIASES.get(norm(name), name)
        if start and text[start - 1] in _QUOTES and text[end : end + 1] == _QUOTES[text[start - 1]]:
            start, end = start - 1, end + 1
        suffix = _LAW_SUFFIX.match(text, end)
        if suffix is not None:
            end = suffix.end()
        out.append(_LawMention(start, end, _with_subs((name,), suffix['sub'] if suffix else None)))
    return out


def _article_id(token: re.Match[str]) -> str:
    no = norm(token['no'])
    if token['add'] is None:
        return no
    gazette = _GAZETTE_NO.fullmatch(norm(token['add']))
    if gazette:
        return f'부칙<제{next(n for n in gazette.groups() if n)}호>{no}'
    return '부칙' + no


def _citation_scopes(text: str, line_scoped: bool):
    numbers = iter(_NUMBER.finditer(text))
    number = next(numbers, None)
    endings = sorted(
        [(m.end(), False) for m in _SENTENCE_END.finditer(text)]
        + ([(m.end(), True) for m in _LINES.finditer(text)] if line_scoped else [])
    )
    for end, line_break in endings:
        while number and number.end() < end:
            number = next(numbers, None)
        if not number or not number.start() < end <= number.end():
            yield end, line_break
    yield len(text), False


def _attributed_numbers(text: str, line_scoped: bool):
    previous: tuple[str, ...] = ()
    start = 0
    for end, line_break in _citation_scopes(text, line_scoped):
        if start == end:
            continue
        sentence = text[start:end]
        mentions = _law_mentions(sentence)
        law_index = 0
        named = ()
        active = ()
        attribution = 'unresolved'
        last_end = 0
        for number in _NUMBER.finditer(sentence):
            left, right = number.span()
            while law_index < len(mentions) and mentions[law_index].end <= left:
                named = active = mentions[law_index].names
                attribution = 'same_sentence'
                law_index += 1
            mention = mentions[law_index - 1] if law_index else None
            relative = _RELATIVE.search(sentence, last_end, left)
            if relative and mention and relative.start() < mention.end:
                relative = None
            if relative:
                active = _with_subs(named or previous, relative['sub'] or relative['only'])
                attribution = 'same_sentence' if named else 'previous_sentence' if previous else 'unresolved'
                left = relative.start()
            elif mention and not sentence[mention.end : left].strip():
                left = mention.start
            names = active or (previous if relative is None else ())
            source = attribution if active else 'previous_sentence' if names else 'unresolved'
            quote_start = len(sentence[:left].rstrip(' \t')) - 1
            quote_end = right + len(sentence[right:]) - len(sentence[right:].lstrip(' \t'))
            if (
                quote_start >= 0
                and (close := _QUOTES.get(sentence[quote_start]))
                and sentence[quote_end : quote_end + 1] == close
            ):
                left, right = quote_start, quote_end + 1
            yield start + left, start + right, names, _article_id(number), source, relative is not None
            last_end = right
        previous = mentions[-1].names if mentions and not line_break else ()
        start = end


def check_spans(
    text: str,
    hits: list[Hit],
    articles: set[tuple[str, str]] | None = None,
    *,
    verified: frozenset[tuple[str, str]] = frozenset(),
    line_scoped: bool = False,
) -> list[CitationSpan]:
    """Validate each original citation, with explicit attribution and no synthetic search hit."""
    provided = {(hit_law(h), h['article_id']): h for h in hits}
    keys = provided.keys() | verified
    registered = LAW_ALIASES.keys() | {law for law, _ in keys}
    out = []
    for start, end, names, no, attribution, relative in _attributed_numbers(text, line_scoped):
        matching = {law for law, article in keys if article == no}
        if not names and not relative and len(matching) == 1:
            names = tuple(matching)
            attribution = 'unique_provided'
        for law in names or (None,):
            hit = provided.get((law, no)) if law else None
            if hit is not None or (law, no) in verified:
                verdict = OK
            elif law and law not in registered and _PARENT.sub('', law) not in registered:
                verdict = OUTSIDE
            elif law and matching:
                verdict = WRONG_LAW
            elif not law and (relative or matching or (articles and sum(a == no for _, a in articles) > 1)):
                verdict = AMBIGUOUS
            elif articles is not None and not any(a == no and (law is None or name == law) for name, a in articles):
                verdict = NONEXISTENT
            else:
                verdict = OUTSIDE
            out.append(CitationSpan(start, end, law, no, verdict, hit, attribution))
    return out


# ---- clause-level highlight spans ----
_CIRCLED_PARAGRAPHS = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚㉛㉜㉝㉞㉟㊱㊲㊳㊴㊵㊶㊷㊸㊹㊺㊻㊼㊽㊾㊿'
_HANGUL_SUBITEMS = '가나다라마바사아자차카타파하'
_BODY_PARAGRAPH = re.compile(rf'^([{_CIRCLED_PARAGRAPHS}])')
_BODY_ITEM = re.compile(r'^([1-9]\d*(?:의[1-9]\d*)?)\.\s+')
_BODY_SUBITEM = re.compile(r'^([가-하])\.\s+')
_CLAUSE_TAIL = re.compile(
    rf'(?:\s*(?:'
    rf'부터\s*{_PART}(?:\s*{_PART})*(?:\s*까지)?'
    rf'|(?:내지|[~∼～-])\s*{_PART}(?:\s*{_PART})*'
    rf'|(?:·|ㆍ|・|,|및|와|과|또는)\s*{_PART}(?:\s*{_PART})*'
    rf'))*'
)
_UNSUPPORTED_RANGE = re.compile(r'\s*(?:부터|내지|[~∼～])')
_CLAUSE_TOKEN = re.compile(
    r'제\s*(?P<para>\d+)\s*항'
    r'|제\s*(?P<item>\d+(?:\s*의\s*\d+)?)\s*호(?:\s*의\s*(?P<item_sub>\d+))?'
    r'|(?P<subitem>[가-하])\s*목'
    r'|(?P<range>부터|내지|[~∼～-])'
    r'|(?P<sep>[·ㆍ・,]|및|와|과|또는)'
)

ClauseRef = tuple[int | None, str | None, str | None]
_MAX_CLAUSE_RANGE = len(_CIRCLED_PARAGRAPHS)


def _expand_clause_range(start: ClauseRef, end: ClauseRef) -> list[ClauseRef] | None:
    """Expand a simple paragraph, item, or subitem range; return None if unsupported."""
    p1, i1, s1 = start
    p2, i2, s2 = end
    if i1 is None and i2 is None and s1 is None and s2 is None:
        if p1 is not None and p2 is not None and 1 <= p1 <= p2 <= _MAX_CLAUSE_RANGE:
            return [(p, None, None) for p in range(p1, p2 + 1)]
        return None
    if p1 == p2 and s1 is None and s2 is None:
        if i1 is not None and i2 is not None and i1.isdigit() and i2.isdigit():
            n1, n2 = int(i1), int(i2)
            if 1 <= n1 <= n2 and (n2 - n1) < _MAX_CLAUSE_RANGE:
                return [(p1, str(i), None) for i in range(n1, n2 + 1)]
        return None
    if (
        p1 == p2
        and i1 == i2
        and s1 is not None
        and s2 is not None
        and s1 in _HANGUL_SUBITEMS
        and s2 in _HANGUL_SUBITEMS
    ):
        idx1, idx2 = _HANGUL_SUBITEMS.index(s1), _HANGUL_SUBITEMS.index(s2)
        if idx1 <= idx2:
            return [(p1, i1, ch) for ch in _HANGUL_SUBITEMS[idx1 : idx2 + 1]]
    return None


def _parse_clause_refs(tail: str) -> list[ClauseRef] | None:
    """Parse paragraph/item/subitem selectors following an article number.

    Returns None when a range expression cannot be expanded reliably so callers
    avoid highlighting only the range start.
    """
    refs: list[ClauseRef] = []
    seen: set[ClauseRef] = set()
    cur_p: int | None = None
    cur_i: str | None = None
    cur_s: str | None = None
    has_part = False
    range_start: ClauseRef | None = None

    def append_ref(ref: ClauseRef) -> None:
        if ref not in seen:
            seen.add(ref)
            refs.append(ref)

    def flush() -> bool:
        nonlocal has_part, range_start
        if not has_part:
            return True
        ref = (cur_p, cur_i, cur_s)
        has_part = False
        if range_start is not None:
            expanded = _expand_clause_range(range_start, ref)
            range_start = None
            if expanded is None:
                return False
            for item in expanded:
                append_ref(item)
            return True
        append_ref(ref)
        return True

    for m in _CLAUSE_TOKEN.finditer(tail):
        if m['range']:
            if range_start is not None:
                return None
            if not flush() or not refs:
                return None
            range_start = refs[-1]
        elif m['sep']:
            if range_start is not None:
                if not flush():
                    return None
                if range_start is not None:
                    return None
            elif not flush():
                return None
        elif m['para']:
            if has_part and (cur_p is not None or cur_i is not None or cur_s is not None):
                if not flush():
                    return None
            cur_p = int(m['para'])
            cur_i = None
            cur_s = None
            has_part = True
        elif m['item']:
            if has_part and (cur_i is not None or cur_s is not None):
                if not flush():
                    return None
            base = re.sub(r'\s+', '', m['item'])
            cur_i = f'{base}의{m["item_sub"]}' if m['item_sub'] else base
            cur_s = None
            has_part = True
        elif m['subitem']:
            if has_part and cur_s is not None:
                if not flush():
                    return None
            cur_s = m['subitem']
            has_part = True

    if not flush() or range_start is not None:
        return None
    return refs


def _highlight_body_spans(body: str, refs: list[ClauseRef]) -> list[tuple[int, int]]:
    """Map parsed clause references to merged character spans inside an article body."""
    if not body or not refs:
        return []
    parsed_lines: list[tuple[int, int, int, str | None, str | None]] = []
    cur_p = 0
    cur_i: str | None = None
    cur_s: str | None = None
    offset = 0
    for line in body.splitlines(keepends=True):
        if mp := _BODY_PARAGRAPH.match(line):
            cur_p = _CIRCLED_PARAGRAPHS.index(mp[1]) + 1
            cur_i = None
            cur_s = None
        elif mi := _BODY_ITEM.match(line):
            cur_i = mi[1]
            cur_s = None
        elif ms := _BODY_SUBITEM.match(line):
            cur_s = ms[1]
        parsed_lines.append((offset, offset + len(line), cur_p, cur_i, cur_s))
        offset += len(line)

    has_paragraphs = any(p > 0 for _, _, p, _, _ in parsed_lines)

    def matches(p: int, i: str | None, s: str | None, ref: ClauseRef) -> bool:
        req_p, req_i, req_s = ref
        if req_p is not None:
            if has_paragraphs:
                if p != req_p:
                    return False
            elif req_p != 1 or (req_i is None and req_s is None):
                return False
        if req_i is not None and i != req_i:
            return False
        if req_s is not None and s != req_s:
            return False
        return True

    selected: list[tuple[int, int]] = []
    for start, end, p, i, s in parsed_lines:
        if any(matches(p, i, s, ref) for ref in refs):
            if selected and selected[-1][1] == start:
                selected[-1] = (selected[-1][0], end)
            else:
                selected.append((start, end))

    out: list[tuple[int, int]] = []
    for start, end in selected:
        trimmed = body[start:end].rstrip('\r\n')
        if trimmed:
            out.append((start, start + len(trimmed)))
    return out


def cited_highlights(
    answer: str,
    hits: list[Hit],
    spans: list[tuple[str, list[CitationSpan]]] | None = None,
) -> dict[tuple[str, str], list[tuple[int, int]]]:
    """Return body highlight spans keyed by (law, article_id) for cited clauses."""
    sources = [(answer, check_spans(answer, hits))] if spans is None else spans
    refs_by_key: dict[tuple[str, str], list[ClauseRef]] = {}
    hit_by_key: dict[tuple[str, str], Hit] = {}

    for text, cite_spans in sources:
        for span in cite_spans:
            if span.verdict != OK or span.hit is None:
                continue
            snippet = text[span.start : span.end]
            head = re.search(rf'{_ARTICLE_HEAD}(?:\s*의\s*\d+)?', snippet)
            if head is None:
                continue
            tail = snippet[head.end() :]
            extra = _CLAUSE_TAIL.match(text, span.end)
            tail_end = extra.end() if extra else span.end
            if extra and extra[0]:
                tail += extra[0]
            if _UNSUPPORTED_RANGE.match(text, tail_end):
                continue
            refs = _parse_clause_refs(tail)
            if not refs:
                continue
            k = (hit_law(span.hit), span.hit['article_id'])
            hit_by_key[k] = span.hit
            bucket = refs_by_key.setdefault(k, [])
            for ref in refs:
                if ref not in bucket:
                    bucket.append(ref)

    result: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for k, refs in refs_by_key.items():
        doc = hit_by_key[k].get('doc', '')
        body = doc.split('\n', 1)[1] if '\n' in doc else doc
        hl = _highlight_body_spans(body, refs)
        if hl:
            result[k] = hl
    return result
