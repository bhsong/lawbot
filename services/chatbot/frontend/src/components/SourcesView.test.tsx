import { render, screen } from '@testing-library/react'
import { SourcesView } from './SourcesView'
import type { Sources } from '../types'

test('highlights only specified spans while preserving complete body text', () => {
  const body = '① 첫째 항 내용\n② 둘째 항 내용\n③ 셋째 항 <script>alert(1)</script>'
  const sources: Sources = {
    groups: [
      {
        label: '✅ 답변에서 인용한 조문',
        open: true,
        items: [
          {
            title: '근로기준법 제60조 연차 유급휴가',
            scores: '유사도 0.900',
            body,
            decree: false,
            highlights: [[body.indexOf('②'), body.indexOf('\n③')]],
          },
        ],
      },
    ],
  }
  const { container } = render(<SourcesView title="검색된 조문" sources={sources} />)
  const cardBody = container.querySelector('.body')!
  expect(cardBody.textContent).toBe(body)
  const marks = cardBody.querySelectorAll('mark.cite-hl')
  expect(marks).toHaveLength(1)
  expect(marks[0].textContent).toBe('② 둘째 항 내용')
  expect(container.querySelector('script')).toBeNull()
})

test('normalizes overlapping or out-of-range highlights and omits marks when empty', () => {
  const body = '① 가나다라\n② 마바사아'
  const sources: Sources = {
    groups: [
      {
        label: '✅ 답변에서 인용한 조문',
        open: true,
        items: [
          { title: '조문1', scores: '', body, decree: false, highlights: [[5, 99], [-3, 6]] },
          { title: '조문2', scores: '', body, decree: false },
        ],
      },
    ],
  }
  const { container } = render(<SourcesView title="검색된 조문" sources={sources} />)
  const bodies = container.querySelectorAll('.body')
  expect(bodies[0].textContent).toBe(body)
  expect(bodies[0].querySelectorAll('mark.cite-hl')).toHaveLength(1)
  expect(bodies[0].querySelector('mark.cite-hl')?.textContent).toBe(body)
  expect(bodies[1].querySelectorAll('mark.cite-hl')).toHaveLength(0)
  expect(screen.getByText('조문2')).toBeVisible()
})

function renderArticle(body: string, highlights?: [number, number][]) {
  const sources: Sources = {
    groups: [
      {
        label: '✅ 답변에서 인용한 조문',
        open: true,
        items: [{ title: '소득세법 제95조', scores: '', body, decree: false, highlights }],
      },
    ],
  }
  const { container } = render(<SourcesView title="검색된 조문" sources={sources} />)
  return container.querySelector('.body')!
}

test('shows law.go.kr image tags as a link to the original image instead of raw HTML', () => {
  const src = 'http://www.law.go.kr/flDownload.do?flSeq=39763405'
  const body = `① 세율은 다음과 같다.\n<img src="${src}" alt="img39763405" >\n┌──┐\n│표│\n└──┘`
  const cardBody = renderArticle(body)
  expect(cardBody.textContent).not.toContain('<img')
  const link = screen.getByRole('link', { name: '[이미지: 원문 보기]' })
  expect(link).toHaveAttribute('href', src)
  expect(link).toHaveAttribute('target', '_blank')
  expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  expect(cardBody.querySelector('img')).toBeNull()
  expect(cardBody.textContent).toBe('① 세율은 다음과 같다.\n[이미지: 원문 보기]\n┌──┐\n│표│\n└──┘')
})

test('shows other image sources as plain text and drops stray closing tags', () => {
  const body = '장려가급(<IMG src="https://example.com/x.png" alt="x"  >?勵加給</img>) 및 <img alt="y">'
  const cardBody = renderArticle(body)
  expect(cardBody.textContent).toBe('장려가급([이미지]?勵加給) 및 [이미지]')
  expect(screen.queryByRole('link')).toBeNull()
})

test('keeps highlights on raw-body offsets around and across image tags', () => {
  const tag = '<img src="http://www.law.go.kr/flDownload.do?flSeq=1" alt="img1" >'
  const body = `① 앞 문장\n${tag}\n② 뒤 문장`
  const cardBody = renderArticle(body, [
    [body.indexOf('①'), body.indexOf('\n<img')],
    [body.indexOf('②'), body.length],
  ])
  const marks = cardBody.querySelectorAll('mark.cite-hl')
  expect(Array.from(marks, (m) => m.textContent)).toEqual(['① 앞 문장', '② 뒤 문장'])
  expect(cardBody.textContent).toBe('① 앞 문장\n[이미지: 원문 보기]\n② 뒤 문장')

  const across = renderArticle(body, [[body.indexOf('앞'), body.indexOf('뒤')]])
  const mark = across.querySelector('mark.cite-hl')!
  expect(mark.textContent).toBe('앞 문장\n[이미지: 원문 보기]\n② ')
  expect(mark.querySelector('a')).not.toBeNull()
})

test('a highlight that ends inside a tag covers the whole tag', () => {
  const tag = '<img src="http://www.law.go.kr/flDownload.do?flSeq=2" alt="img2" >'
  const body = `가${tag}나`
  const cardBody = renderArticle(body, [[0, 5]])
  const marks = cardBody.querySelectorAll('mark.cite-hl')
  expect(Array.from(marks, (m) => m.textContent)).toEqual(['가[이미지: 원문 보기]'])
  expect(cardBody.textContent).toBe('가[이미지: 원문 보기]나')
})
