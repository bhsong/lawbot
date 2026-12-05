# tests/test_citation.py  →  인용·거절 판정 공통 모듈 (citation): 파싱·형식 검증·화면 간결형과 eval_v4가 같은 판정을 쓰는지
import subprocess
import sys
import types

import pandas as pd
import pytest

import lawbot_tools.eval_v4 as ev
from lawbot import citation as ci
from lawbot.answer_format import cited_hits, concise
from lawbot.paths import V4_ARTICLES


def hit(law, no, title='제목'):
    return {'law': law, 'article_id': no, 'title': title, 'doc': f'{law} {no}({title})\n본문', 'score': 0.5}


def v4_articles():
    """실제 v4 조문 CSV를 검색기처럼 읽은 전체 조문 키 (비삭제 415개)"""
    d = pd.read_csv(V4_ARTICLES, encoding='utf-8-sig')
    d = d[d['deleted'] == 0]
    return ci.article_keys(types.SimpleNamespace(ids=d['article_no'].to_numpy(), laws=d['law'].to_numpy()))


# ---- 파싱 ----
@pytest.mark.parametrize(
    'text,expected',
    [
        (
            '근로기준법 제26조(해고의 예고), 최저임금법 제26조',
            [('근로기준법', '제26조'), ('최저임금법', '제26조')],
        ),  # 번호가 겹치는 법령
        ('근로기준법 제43조, 제43조의2', [('근로기준법', '제43조'), ('근로기준법', '제43조의2')]),  # 이어 쓴 번호
        (
            '퇴직급여법 제8조, 고평법 제19조',
            [('근로자퇴직급여 보장법', '제8조'), ('남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률', '제19조')],
        ),  # 줄임말
        (
            '근로기준법 시행령 제5조, 근로기준법 제5조',
            [('근로기준법 시행령', '제5조'), ('근로기준법', '제5조')],
        ),  # 하위법령 구분
        ('최저임금법 시행규칙 제2조, 제3조', [('최저임금법 시행규칙', '제2조'), ('최저임금법 시행규칙', '제3조')]),
        ('근로 기준법 제 26 조', [('근로기준법', '제26조')]),  # 띄어쓰기
        ('제26조, 제27조', [(None, '제26조'), (None, '제27조')]),  # 법령명 없음
        ('해당 없음 (제공된 조문: 근로기준법 제34조)', []),  # 거절 형식
        ('  해당 없음', []),
    ],
)
def test_parse(text, expected):
    assert ci.parse(text) == expected


def test_citations_reads_cite_section():
    ans = '【결론】근로기준법 제1조\n【근거 조문】근로기준법 시행령 제5조\n【설명】근로기준법 제99조'
    assert ci.citations(ans) == [('근로기준법 시행령', '제5조')]
    assert not ev.cite_gold(ans, '근로기준법 제5조')  # 시행령 조문은 법률 조문의 정답이 아님


def test_eval_v4_uses_citation_module():
    assert ev.citations is ci.citations and ev.refused is ci.refused and ev.LAW_ALIASES is ci.LAW_ALIASES
    assert ev.key(hit('최저임금법', '제6조')) == '최저임금법 제6조'


# ---- 거절 ----
@pytest.mark.parametrize(
    'answer,expected',
    [
        ('【결론】\n제공된 조문만으로는 확인할 수 없습니다.', True),  # 4B 학습 문구
        ('【결론】\n노동법 내용이라 날씨에 대한 근거를 찾을 수 없습니다.\n【근거 조문】\n근거 조문 없음', True),  # 27B
        ('【결론】\n해당 질문에 대해 답변할 수 없습니다.', True),
        (
            '【결론】\n제공된 [참고 조문]은 근로기준법 관련 내용으로, 김치찌개 조리법에 대한 근거를 찾을 수 없습니다.\n【근거 조문】\n근거 조문 없음',
            True,
        ),  # 27B (튜닝 전)
        ('【결론】\n노동법 관련 내용만 포함되어 있어 해당 질문에 대해 답변할 수 없습니다.', True),  # 27B (튜닝 전)
        ('【결론】\n사용자는 정당한 이유 없이 해고할 수 없습니다.', False),  # 법 내용의 '할 수 없'
        ('【결론】\n예고해야 합니다.\n【설명】\n- 확인할 수 없는 경우도 있음', False),  # 결론 밖
    ],
)
def test_refused(answer, expected):
    assert ci.refused(answer) is expected


# ---- 형식 검증 ----
HITS = [
    hit('근로기준법', '제26조', '해고의 예고'),
    hit('최저임금법', '제6조', '최저임금의 효력'),
    hit('근로기준법', '제43조', '임금 지급'),
]


def verdicts(text, hits=HITS, articles=None):
    return [(law, no, v) for law, no, v, _ in ci.check(ci.parse(text), hits, articles)]


def test_check_verdicts():
    arts = v4_articles()
    assert len(arts) == 415
    assert verdicts('근로기준법 제26조, 최저임금법 제6조', articles=arts) == [
        ('근로기준법', '제26조', 'ok'),
        ('최저임금법', '제6조', 'ok'),
    ]
    assert verdicts('최저임금법 제26조', articles=arts) == [
        ('최저임금법', '제26조', 'wrong_law')
    ]  # 같은 번호 다른 법령
    assert verdicts('근로기준법 제43조의2', articles=arts) == [('근로기준법', '제43조의2', 'outside')]  # 제43조와 구분
    assert verdicts('근로기준법 제36조', articles=arts) == [('근로기준법', '제36조', 'outside')]
    assert verdicts('근로기준법 제35조', articles=arts) == [('근로기준법', '제35조', 'nonexistent')]  # 삭제 조문
    assert verdicts('근로기준법 제999조', articles=arts) == [('근로기준법', '제999조', 'nonexistent')]
    assert verdicts('근로기준법 시행령 제36조', articles=arts) == [('근로기준법 시행령', '제36조', 'nonexistent')]
    assert verdicts('제6조', articles=arts) == [(None, '제6조', 'ok')]  # 번호가 검색 결과에 하나
    assert verdicts('제2조', articles=arts) == [(None, '제2조', 'ambiguous')]  # 7개 법령에 있음
    assert verdicts('제999조', articles=arts) == [(None, '제999조', 'nonexistent')]
    assert verdicts('최저임금법 제7조', articles=None) == [
        ('최저임금법', '제7조', 'outside')
    ]  # 전체 목록 없음: 존재 미확인


def test_check_ambiguous_in_hits():
    hits = [hit('근로기준법', '제2조', '정의'), hit('최저임금법', '제2조', '정의')]
    assert verdicts('제2조(정의)', hits) == [(None, '제2조', 'ambiguous')]
    assert verdicts('최저임금법 제2조(정의)', hits) == [('최저임금법', '제2조', 'ok')]


# ---- 화면 간결형 (answer_format) ----
def test_concise_hides_27b_refusal():
    raw = (
        '【결론】\n제공된 [참고 조문]은 노동법 내용으로, 영화 추천에 대한 근거를 찾을 수 없습니다.\n\n'
        '【근거 조문】\n근로기준법 제26조(해고의 예고)'
    )
    assert concise(raw, HITS) == '제공된 [참고 조문]은 노동법 내용으로, 영화 추천에 대한 근거를 찾을 수 없습니다.'


def test_concise_alias_citation():
    hits = [hit('근로자퇴직급여 보장법', '제8조', '퇴직금제도의 설정 등'), hit('근로기준법', '제8조', '폭행의 금지')]
    raw = '【결론】\n퇴직금을 줘야 합니다.\n\n【근거 조문】\n퇴직급여법 제8조(퇴직금제도의 설정 등)'
    assert concise(raw, hits).endswith('근거: 근로자퇴직급여 보장법 제8조(퇴직금제도의 설정 등)')
    assert cited_hits('퇴직급여법 제8조', hits) == ([hits[0]], [])


def test_cited_hits_wrong_law_and_order():
    assert cited_hits('최저임금법 제26조', HITS) == ([], ['제26조'])  # 다른 법령의 같은 번호는 인정하지 않음
    used, unknown = cited_hits('근로기준법 제43조, 제26조', HITS)
    assert used == [HITS[2], HITS[0]] and unknown == []  # 인용한 순서


def test_no_model_imports():
    """인용 판정·화면 후처리는 torch·mlx·웹 서버를 올리지 않는다"""
    code = (
        'import sys, lawbot.citation, lawbot.answer_format; '
        "print(sorted(m for m in ('torch', 'mlx', 'mlx_lm', 'sentence_transformers', 'fastapi') if m in sys.modules))"
    )
    out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == '[]'


def test_chatbot_never_imports_model_libraries():
    """모델은 모두 모델 서버에: 웹앱·평가·배포 검사는 torch·mlx·sentence_transformers·모델 서버 패키지를 올리지 않는다"""
    code = (
        'import sys, lawbot.web, lawbot.service, lawbot_tools.eval_v4, lawbot.check_deploy; '
        "print(sorted(m for m in ('torch', 'mlx', 'mlx_lm', 'sentence_transformers', 'lawbot_model_server') "
        'if m in sys.modules))'
    )
    out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == '[]'


@pytest.mark.parametrize(
    'answer,expected',
    [
        # val Q0110: 답한 뒤 단서 문장에서 한계를 밝힘 → 거절 아님
        (
            '【결론】\n국적을 이유로 차별하는 것은 근로기준법에 따라 금지됩니다. 다만, 제공된 조문에는 신고 절차가 포함되어 있지 않아, '
            '구제 절차는 확인할 수 없습니다.\n\n【근거 조문】\n근로기준법 제6조',
            False,
        ),
        ('【결론】\n금지됩니다.\n단, 구제 절차는 확인할 수 없습니다.', False),
        # 첫 문장이 거절이면 뒤에 '다만'이 있어도 거절 (val Q4935·Q0023 형식)
        (
            '【결론】\n참고 조문만으로는 차별에 해당하는지 판단할 수 없습니다.\n다만, 고용형태에 따른 차별 금지 규정은 있습니다.',
            True,
        ),
        # 맥락 문장 뒤 '따라서 …'로 거절 (범위 밖 답변 형식)
        (
            '【결론】\n제공된 [참고 조문]은 노동관계 내용만 다룹니다.\n따라서 월세 인상 한도에 대해 답변할 수 없습니다.',
            True,
        ),
        ('【결론】\n제공된 조문에는 처벌 규정이 포함되어 있지 않아 확인할 수 없습니다.', True),
        (
            '【결론】\n단순히 지각했다는 이유만으로는 해고할 수 없습니다.',
            False,
        ),  # '단순히'는 단서가 아님 (거절 표현도 없음)
    ],
)
def test_refused_caveat_sentence(answer, expected):
    assert ci.refused(answer) is expected


def test_parse_tax_and_insurance_laws_and_their_short_names():
    """v5 세금·보험 법령 (docs/archives/v5-tax-scope.md 3-2). 줄임말은 정식 이름으로"""
    text = '소득세법 제59조의2, 같은 법 시행령 제118조의4는 아니고 조특법 제95조의2와 보험료징수법 제13조, 건강보험법 제69조'
    assert ci.parse(text)[:1] == [('소득세법', '제59조의2')]
    assert ('조세특례제한법', '제95조의2') in ci.parse(text)
    assert ('고용보험 및 산업재해보상보험의 보험료징수 등에 관한 법률', '제13조') in ci.parse(text)
    assert ('국민건강보험법', '제69조') in ci.parse(text)
    assert ci.parse('소득세법 시행령 제202조') == [('소득세법 시행령', '제202조')]


def test_parse_addendum_articles():
    """부칙 특례 행의 번호 '부칙<제20903호>제4조'. 괄호 표기도 같은 번호로. 공포번호 없는 '부칙 제4조'는 본칙 제4조가 아님"""
    assert ci.parse('국민연금법 부칙<제20903호>제4조') == [('국민연금법', '부칙<제20903호>제4조')]
    assert ci.parse('국민연금법 부칙(제20903호) 제4조, 제88조') == [
        ('국민연금법', '부칙<제20903호>제4조'),
        ('국민연금법', '제88조'),
    ]
    assert ci.parse('국민연금법 부칙 제4조') == [('국민연금법', '부칙제4조')]


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('이는 근로기준법 제26조, (제43조)입니다.', [('근로기준법 제26조', 'ok'), ('제43조', 'ok')]),
        ('근로기준법에 따릅니다. (제26조)', [('제26조', 'ok')]),
        ('(제26조)와 제999조', [('제26조', 'ok'), ('제999조', 'outside')]),
        ('법 제26조', [('법 제26조', 'ambiguous')]),
        (
            '근로기준법 제26조. 법 제43조, 같은 법 제26조, 동법 제43조',
            [('근로기준법 제26조', 'ok'), ('법 제43조', 'ok'), ('같은 법 제26조', 'ok'), ('동법 제43조', 'ok')],
        ),
        (
            '근로기준법 제26조. 같은 법 시행령 제26조, 제43조. 같은 법 제43조',
            [
                ('근로기준법 제26조', 'ok'),
                ('같은 법 시행령 제26조', 'wrong_law'),
                ('제43조', 'wrong_law'),
                ('같은 법 제43조', 'ambiguous'),
            ],
        ),
        (
            '근로기준법 시행령 제26조. 동법 제26조. 같은 법 시행규칙 제26조',
            [
                ('근로기준법 시행령 제26조', 'wrong_law'),
                ('동법 제26조', 'wrong_law'),
                ('같은 법 시행규칙 제26조', 'ambiguous'),
            ],
        ),
        (
            '근로기준법 제26조, 사회복지사업법 제26조제1호, 「알 수 없는 법」 제43조,'
            ' 공공 복지에 관한 법률 제26조, 새복지법 시행령 제43조, (제26조)',
            [
                ('근로기준법 제26조', 'ok'),
                ('사회복지사업법 제26조제1호', 'outside'),
                ('「알 수 없는 법」 제43조', 'outside'),
                ('공공 복지에 관한 법률 제26조', 'outside'),
                ('새복지법 시행령 제43조', 'outside'),
                ('제26조', 'outside'),
            ],
        ),
    ],
)
def test_span_citations_keep_original_offsets_and_law_context(text, expected):
    assert [(text[c.start : c.end], c.verdict) for c in ci.check_spans(text, HITS)] == expected


def test_number_without_previous_law_does_not_guess_among_provided_laws():
    cites = ci.check_spans('제2조', [hit('근로기준법', '제2조'), hit('최저임금법', '제2조')])
    assert [(c.law, c.verdict) for c in cites] == [(None, 'ambiguous')]


def test_concise_marks_each_original_occurrence_only_after_completion():
    raw = (
        '【결론】🙂 근로기준법 제999조 제2항에 따릅니다(제999조).\n'
        '【근거 조문】근로기준법 제26조\n사회복지사업법 제26조제1호(정의)'
    )
    assert '⚠' not in concise(raw, HITS, done=False)
    shown = concise(raw, HITS)
    assert '🙂 근로기준법 제999조 제2항⚠확인되지 않은 인용에 따릅니다(제999조⚠확인되지 않은 인용).' in shown
    assert '사회복지사업법 제26조제1호⚠확인되지 않은 인용' in shown
    assert '근거: 근로기준법 제26조(해고의 예고)' in shown


# ---- clause-level highlight spans ----
def test_cited_highlights_match_paragraph_item_and_subitem():
    body = (
        '① 사용자는 1년간 80퍼센트 이상 출근한 근로자에게 15일의 유급휴가를 주어야 한다.\n'
        '② 사용자는 계속하여 근로한 기간이 1년 미만인 근로자에게 1개월 개근 시 1일의 유급휴가를 주어야 한다.\n'
        '④ 다음 각 호의 어느 하나에 해당하는 경우는 제외한다.\n'
        '1. 첫째 호 내용\n'
        '2. 둘째 호 내용\n'
        '3. 셋째 호 내용\n'
        '가. 셋째 호 가목\n'
        '나. 셋째 호 나목'
    )
    h = {
        'law': '근로기준법',
        'article_id': '제60조',
        'title': '연차 유급휴가',
        'doc': f'근로기준법 제60조(연차 유급휴가)\n{body}',
    }

    spans = ci.cited_highlights(
        '【결론】근로기준법 제60조제1항에 따라 15일입니다.\n【근거 조문】근로기준법 제60조제1항', [h]
    )
    assert [body[s:e] for s, e in spans[('근로기준법', '제60조')]] == [
        '① 사용자는 1년간 80퍼센트 이상 출근한 근로자에게 15일의 유급휴가를 주어야 한다.'
    ]

    spans_item = ci.cited_highlights('근로기준법 제60조 제4항 제3호에 해당합니다.', [h])
    assert [body[s:e] for s, e in spans_item[('근로기준법', '제60조')]] == [
        '3. 셋째 호 내용\n가. 셋째 호 가목\n나. 셋째 호 나목'
    ]

    spans_sub = ci.cited_highlights('근로기준법 제60조제4항제3호가목에 해당합니다.', [h])
    assert [body[s:e] for s, e in spans_sub[('근로기준법', '제60조')]] == ['가. 셋째 호 가목']

    spans_multi = ci.cited_highlights('근로기준법 제60조 제1항 및 제2항, 제60조제4항제1호·제3호가목', [h])
    assert [body[s:e] for s, e in spans_multi[('근로기준법', '제60조')]] == [
        '① 사용자는 1년간 80퍼센트 이상 출근한 근로자에게 15일의 유급휴가를 주어야 한다.\n'
        '② 사용자는 계속하여 근로한 기간이 1년 미만인 근로자에게 1개월 개근 시 1일의 유급휴가를 주어야 한다.',
        '1. 첫째 호 내용',
        '가. 셋째 호 가목',
    ]


def test_cited_highlights_skip_whole_article_and_support_item_only_articles():
    body = '이 법에서 사용하는 용어의 뜻은 다음과 같다.\n1. "근로자"란\n1의2. "가지호"란\n2. "사용자"란'
    h = {
        'law': '근로기준법',
        'article_id': '제2조',
        'title': '정의',
        'doc': f'근로기준법 제2조(정의)\n{body}',
    }
    assert ci.cited_highlights('근로기준법 제2조에 따릅니다.', [h]) == {}
    assert ci.cited_highlights('근로기준법 제2조제1항에 따릅니다.', [h]) == {}
    spans = ci.cited_highlights('근로기준법 제2조제1항제1호의2 및 제2호에 따릅니다.', [h])
    assert [body[s:e] for s, e in spans[('근로기준법', '제2조')]] == ['1의2. "가지호"란\n2. "사용자"란']


def test_cited_highlights_expand_ranges_and_skip_unsupported_ranges():
    body = (
        '① 첫째 항\n② 둘째 항\n③ 셋째 항\n④ 넷째 항\n1. 첫째 호\n2. 둘째 호\n3. 셋째 호\n가. 가목\n나. 나목\n다. 다목'
    )
    h = {
        'law': '근로기준법',
        'article_id': '제60조',
        'title': '연차 유급휴가',
        'doc': f'근로기준법 제60조(연차 유급휴가)\n{body}',
    }

    r1 = ci.cited_highlights('근로기준법 제60조제1항부터 제3항까지에 따릅니다.', [h])
    assert [body[s:e] for s, e in r1[('근로기준법', '제60조')]] == ['① 첫째 항\n② 둘째 항\n③ 셋째 항']

    r2 = ci.cited_highlights('근로기준법 제60조 제1항 내지 제3항을 적용합니다.', [h])
    assert [body[s:e] for s, e in r2[('근로기준법', '제60조')]] == ['① 첫째 항\n② 둘째 항\n③ 셋째 항']

    r3 = ci.cited_highlights('근로기준법 제60조제4항제1호부터 제3호까지 중 가목부터 다목까지', [h])
    assert [body[s:e] for s, e in r3[('근로기준법', '제60조')]] == [
        '1. 첫째 호\n2. 둘째 호\n3. 셋째 호\n가. 가목\n나. 나목\n다. 다목'
    ]

    r4 = ci.cited_highlights('근로기준법 제60조제4항제3호가목~다목에 해당합니다.', [h])
    assert [body[s:e] for s, e in r4[('근로기준법', '제60조')]] == ['가. 가목\n나. 나목\n다. 다목']

    # Unsupported cross-article or branched ranges must not partially highlight only the start clause.
    assert ci.cited_highlights('근로기준법 제60조제1항부터 제61조제2항까지 적용됩니다.', [h]) == {}
    assert ci.cited_highlights('근로기준법 제60조제4항제1호의2부터 제3호까지 적용됩니다.', [h]) == {}
    assert ci.cited_highlights('근로기준법 제60조제1항부터 제1000000000항까지 적용됩니다.', [h]) == {}
    assert ci.cited_highlights('근로기준법 제60조제4항제1호부터 제1000000000호까지 적용됩니다.', [h]) == {}
