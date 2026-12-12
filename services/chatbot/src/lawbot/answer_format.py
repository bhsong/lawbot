"""Post-process raw model output into the concise display form (conclusion + basis).

The model input ([참고 조문]) and the raw output are unchanged; only the display format changes.
"""

import re
from dataclasses import dataclass

from lawbot.citation import OK, CitationSpan, check, check_spans, hit_key, hit_law, key, parse, refused
from lawbot.hits import Hit

SECTION = re.compile(r'【(결론|근거 조문|설명|참고)】')
UNVERIFIED = '⚠확인되지 않은 인용'
UNVERIFIED_GROUNDS_HEADER = '\n\n확인되지 않은 근거:\n'


def sections(raw):
    """Return ``{'결론': ..., '근거 조문': ...}``. While generating, the last section may be incomplete."""
    marks = list(SECTION.finditer(raw))
    return {
        m[1]: raw[m.end() : marks[i + 1].start() if i + 1 < len(marks) else len(raw)].strip()
        for i, m in enumerate(marks)
    }


def hit_label(h: Hit) -> str:
    return f'{hit_law(h)} {h["article_id"]}({h["title"]})'


def cited_hits(cite_text, hits: list[Hit]):
    """Return articles actually cited in the 【근거 조문】 text: (retrieved hits, numbers missing from the hits or without an identifiable law).

    Citation parsing and verdicts come from the citation module shared with eval_v4 scoring: abbreviations
    ('퇴직급여법') are accepted, and numbers written without a law name inherit the preceding law. Numbers with
    no law name at all are accepted only when exactly one retrieved hit has that number.
    """
    used, unknown = [], []
    for _, no, verdict, h in check(parse(cite_text), hits):
        if verdict == OK:
            if h not in used:
                used.append(h)
        elif no not in unknown:
            unknown.append(no)
    return used, unknown


def concise(raw, hits: list[Hit], done=True):
    """Render the conclusion and evidence, annotating only the completed answer."""
    if done:
        return review_answer(raw, hits).render()
    sec = sections(raw)
    if '결론' not in sec:
        if not done and '【결론】'.startswith(raw.strip()):  # marker still being written
            return ''
        return raw.strip()
    out = sec['결론']
    # refusals show only the conclusion, without basis lines (includes the untuned 27B refusal wording)
    if refused(raw):
        return out
    if '설명' in sec or '참고' in sec:  # Wait for the whole evidence section.
        used, unknown = cited_hits(sec.get('근거 조문', ''), hits)
        if used:
            out += '\n\n근거: ' + ', '.join(hit_label(h) for h in used)
        if unknown:
            out += f'\n\n⚠ 검색된 조문에서 확인되지 않은 인용: {", ".join(unknown)}'
        if not used and not unknown:
            out += '\n\n⚠ 인용 조문 없음: 오른쪽 조문을 직접 확인하세요.'
    return out


def answer_citations(raw, hits: list[Hit]):
    """Return verified hits, unverified article numbers and refusal for the completed answer."""
    review = review_answer(raw, hits)
    unknown = (
        []
        if review.refused
        else list(dict.fromkeys(c.article_id for c in review.ground_cites + review.conclusion_cites if c.verdict != OK))
    )
    return review.used(), unknown, review.refused


def mark_unverified(text, citations):
    parts = []
    start = 0
    for cite in citations:
        if cite.verdict != OK and cite.end > start:
            parts.extend((text[start : cite.end], UNVERIFIED))
            start = cite.end
    parts.append(text[start:])
    return ''.join(parts)


@dataclass(frozen=True)
class AnswerReview:
    """The parsed answer: conclusion and basis sections with their citation checks."""

    conclusion: str
    grounds: str
    conclusion_cites: list[CitationSpan]
    ground_cites: list[CitationSpan]
    refused: bool
    structured: bool

    def used(self) -> list[Hit]:
        if self.refused:
            return []
        hits: dict[str, Hit] = {}
        for cite in self.ground_cites + self.conclusion_cites:
            if cite.hit is not None:
                hits.setdefault(hit_key(cite.hit), cite.hit)
        return list(hits.values())

    def unverified(self) -> list[tuple[str, CitationSpan]]:
        return list(
            {
                (c.start, c.end): (self.grounds[c.start : c.end], c) for c in self.ground_cites if c.verdict != OK
            }.values()
        )

    def render(self) -> str:
        """Return the display text: the conclusion plus a basis line of verified citations and a list of unverified ones."""
        text = mark_unverified(self.conclusion, self.conclusion_cites)
        if self.refused or not self.structured:
            return text
        labels = list(
            dict.fromkeys(
                hit_label(c.hit) if c.hit is not None else key(c.law, c.article_id)
                for c in self.ground_cites + self.conclusion_cites
                if c.verdict == OK
            )
        )
        unknown = self.unverified()
        if labels:
            text += '\n\n근거: ' + ', '.join(labels)
        if unknown:
            text += UNVERIFIED_GROUNDS_HEADER + '\n'.join(label + UNVERIFIED for label, _ in unknown)
        if not labels and not unknown:
            text += '\n\n⚠ 인용 조문 없음: 오른쪽 조문을 직접 확인하세요.'
        return text


def calculator_evidence(calculation) -> frozenset[tuple[str, str]]:
    """Return only the statute keys verified by a completed calculation."""
    if calculation.get('status') != 'calculated':
        return frozenset()
    return frozenset((law, no) for entry in calculation['articles'] for law, _, no in (entry.rpartition(' '),))


def review_answer(
    raw: str, hits: list[Hit], articles: set[tuple[str, str]] | None = None, *, verified=frozenset()
) -> AnswerReview:
    """Check the conclusion and each independent ground line."""
    sec = sections(raw)
    structured = '결론' in sec
    text = sec['결론'] if structured else raw.strip()
    grounds = sec.get('근거 조문', '') if structured else ''
    if grounds.startswith('해당 없음'):
        grounds = ''
    basis = check_spans(grounds, hits, articles, verified=verified, line_scoped=True)
    return AnswerReview(
        text, grounds, check_spans(text, hits, articles, verified=verified), basis, refused(raw), structured
    )
