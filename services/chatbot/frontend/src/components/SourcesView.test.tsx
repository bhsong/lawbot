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
