import { fireEvent, render, screen, within } from '@testing-library/react'
import { ChangeView, highlightedText } from './ChangeView'
import { EventList } from './EventList'
import type { CalendarChange } from './types'

test('highlighting preserves complete source text, newlines and Unicode', () => {
  const before = '제1조\n① 신청은 서면으로 한다. 📝\n② 기록한다.'
  const after = '제1조\n① 신청은 서면 또는 전자문서로 한다. 📝\n② 기록한다.'
  const { container } = render(<div>{highlightedText(after, before, 'ins')}</div>)
  expect(container.textContent).toBe(after)
  expect(container.querySelector('ins')).toHaveTextContent('또는 전자문서')
})

test('literal markup in source text cannot inject HTML', () => {
  const text = '<script>alert(1)</script>\n신설'
  const { container } = render(<div>{highlightedText(text, '', 'ins')}</div>)
  expect(container.textContent).toBe(text)
  expect(container.querySelector('script')).toBeNull()
})

const storedChange: CalendarChange = {
  id: 'effective', date: '2026-12-08', lawName: '[예시] 가상법', article: '제2조',
  summary: '제2조 삭제', status: '시행일 자동 확인 · 비교 미확인', before: '##### 제2조\n\n종전 원문\n',
  after: '##### 제2조\n\n삭제 <2026.4.7>\n', comparable: false, promulgatedOn: '2026-04-07',
  effectiveOn: '2026-12-08', sourceUrl: null, collectedAt: null, verifiedAt: null,
}

function renderChange(change: CalendarChange) {
  return render(<ChangeView change={change} demo={false} titleId="lc-detail-title" descriptionId="lc-detail-description" />)
}

test('shows both stored originals with highlighting and no verification labels', () => {
  renderChange(storedChange)
  const comparison = screen.getByRole('group', { name: '저장 원문 비교' })
  expect(screen.queryByText(storedChange.status)).not.toBeInTheDocument()
  expect(screen.queryByText(/효력 미검증|비교 미확인/)).not.toBeInTheDocument()
  expect(within(comparison).getByRole('heading', { name: 'Before · 저장 구판' })).toBeVisible()
  expect(within(comparison).getByRole('heading', { name: 'After · 저장 신판' })).toBeVisible()
  const [before, after] = comparison.querySelectorAll('pre')
  expect(before.textContent).toBe(storedChange.before)
  expect(after.textContent).toBe(storedChange.after)
  expect(after.querySelector('ins')?.textContent).toBe('삭제 <2026.4.7>')
  expect(screen.queryByRole('heading', { name: /시행 직전|시행 이후/ })).not.toBeInTheDocument()
})

test('shows an available stored original without inferring a repeal or highlighting an absent side', () => {
  renderChange({ ...storedChange, after: null })
  const comparison = screen.getByRole('group', { name: '저장 원문 비교' })
  expect(within(comparison).getByText('저장 신판 없음')).toBeVisible()
  expect(comparison.querySelector('pre')?.textContent).toBe(storedChange.before)
  expect(comparison.querySelector('del')).toBeNull()
  expect(within(comparison).queryByText(/삭제/)).not.toBeInTheDocument()
})

test('does not highlight unchanged middle clauses when two distant lines change', () => {
  const before = [
    '##### 제12조 (실비변상적 급여의 범위)',
    '',
    '다음 각 호의 것을 말한다. <개정 2025.12.31>',
    '',
    '  1\\. 안 바뀐 첫째 호 본문',
    '  2\\. 안 바뀐 둘째 호 본문',
    '  17\\. 「지방자치분권 및 지역균형발전에 관한 특별법」에 따른 이전지원금',
  ].join('\n')
  const after = [
    '##### 제12조 (실비변상적 급여의 범위)',
    '',
    '다음 각 호의 것을 말한다. <개정 2025.12.31, 2026.12.1>',
    '',
    '  1\\. 안 바뀐 첫째 호 본문',
    '  2\\. 안 바뀐 둘째 호 본문',
    '  17\\. 「지방자치분권 및 균형성장에 관한 특별법」에 따른 이전지원금',
  ].join('\n')

  const { container } = render(<div>{highlightedText(after, before, 'ins')}</div>)
  expect(container.textContent).toBe(after)
  const inserted = Array.from(container.querySelectorAll('ins')).map((el) => el.textContent)
  expect(inserted.join(' ')).not.toContain('안 바뀐 첫째 호 본문')
  expect(inserted.join(' ')).not.toContain('안 바뀐 둘째 호 본문')
  expect(inserted.some((s) => s?.includes('2026.12.1'))).toBe(true)
  expect(inserted.some((s) => s?.includes('균형성장'))).toBe(true)
})

test('defaults to changed-only view for multi-clause articles and toggles to full article', () => {
  const multiClause: CalendarChange = {
    ...storedChange,
    lawName: '소득세법 시행령',
    article: '제12조',
    summary: '제12조 변경 · 시행일 자동 확인',
    before: [
      '##### 제12조 (실비변상적 급여의 범위)',
      '',
      '다음 각 호의 것을 말한다. <개정 2025.12.31>',
      '',
      '  1\\. 안 바뀐 첫째 호',
      '  2\\. 안 바뀐 둘째 호',
      '  17\\. 「지방자치분권 및 지역균형발전에 관한 특별법」 이전지원금',
    ].join('\n'),
    after: [
      '##### 제12조 (실비변상적 급여의 범위)',
      '',
      '다음 각 호의 것을 말한다. <개정 2025.12.31, 2026.12.1>',
      '',
      '  1\\. 안 바뀐 첫째 호',
      '  2\\. 안 바뀐 둘째 호',
      '  17\\. 「지방자치분권 및 균형성장에 관한 특별법」 이전지원금',
    ].join('\n'),
  }
  renderChange(multiClause)
  expect(screen.getByText(/실제 변경 구간:.*제17호/)).toBeVisible()
  const comparison = screen.getByRole('group', { name: '저장 원문 비교' })
  expect(comparison.textContent).toContain('17\\.')
  expect(comparison.textContent).not.toContain('안 바뀐 첫째 호')

  fireEvent.click(screen.getByRole('button', { name: '조문 전체 보기' }))
  expect(comparison.textContent).toContain('안 바뀐 첫째 호')
  expect(comparison.querySelectorAll('pre')[1].textContent).toBe(multiClause.after)

  fireEvent.click(screen.getByRole('button', { name: '바뀐 부분만 보기' }))
  expect(comparison.textContent).not.toContain('안 바뀐 첫째 호')
})

test('EventList items do not show the verification status', () => {
  render(<EventList changes={[storedChange]} onOpen={vi.fn()} />)
  expect(screen.getByRole('button', { name: /가상법 제2조.*제2조 삭제/ })).toBeVisible()
  expect(screen.queryByText(storedChange.status)).not.toBeInTheDocument()
})

test('EventList annotates actual changed clauses on whole-article entries', () => {
  const multiClause: CalendarChange = {
    ...storedChange,
    lawName: '소득세법 시행령',
    article: '제12조',
    summary: '제12조 변경 · 시행일 자동 확인',
    before: '##### 제12조\n\n  1\\. 유지\n  17\\. 지역균형발전',
    after: '##### 제12조\n\n  1\\. 유지\n  17\\. 균형성장',
  }
  render(<EventList changes={[multiClause]} onOpen={vi.fn()} />)
  expect(screen.getByText(/실제 변경: 제17호/)).toBeVisible()
})

test('includes substantively changed intro text alongside changed items', () => {
  const withIntroChange: CalendarChange = {
    ...storedChange,
    article: '제12조',
    before: [
      '##### 제12조',
      '',
      '지급 기한은 10일 이내로 한다.',
      '',
      '  1\\. 기존 첫째 호',
      '  2\\. 안 바뀐 둘째 호',
    ].join('\n'),
    after: [
      '##### 제12조',
      '',
      '지급 기한은 20일 이내로 한다.',
      '',
      '  1\\. 변경된 첫째 호',
      '  2\\. 안 바뀐 둘째 호',
    ].join('\n'),
  }
  renderChange(withIntroChange)
  expect(screen.getByText(/실제 변경 구간:.*본문, 제1호/)).toBeVisible()
  const comparison = screen.getByRole('group', { name: '저장 원문 비교' })
  expect(comparison.textContent).toContain('20일')
  expect(comparison.textContent).toContain('변경된 첫째 호')
  expect(comparison.textContent).not.toContain('안 바뀐 둘째 호')
})

test('preserves original document order when an inserted item precedes a modified item', () => {
  const insertedMiddle: CalendarChange = {
    ...storedChange,
    article: '제12조',
    before: [
      '##### 제12조',
      '',
      '  1\\. 유지 첫째 호',
      '  2\\. 기존 둘째 호',
      '  3\\. 유지 셋째 호',
    ].join('\n'),
    after: [
      '##### 제12조',
      '',
      '  1\\. 유지 첫째 호',
      '  1의2\\. 신설 호',
      '  2\\. 변경 둘째 호',
      '  3\\. 유지 셋째 호',
    ].join('\n'),
  }
  renderChange(insertedMiddle)
  expect(screen.getByText(/실제 변경 구간:.*제1호의2, 제2호/)).toBeVisible()
  const comparison = screen.getByRole('group', { name: '저장 원문 비교' })
  const afterPre = comparison.querySelectorAll('pre')[1].textContent ?? ''
  expect(afterPre.indexOf('1의2\\. 신설 호')).toBeLessThan(afterPre.indexOf('2\\. 변경 둘째 호'))
  expect(afterPre).not.toContain('…')
})

test('includes changed article title alongside changed paragraphs in focus view', () => {
  const titleChanged: CalendarChange = {
    ...storedChange,
    article: '제12조',
    before: [
      '##### 제12조 (종전 제목)',
      '',
      '**①** 첫째 항 구판',
      '**②** 둘째 항 유지',
    ].join('\n'),
    after: [
      '##### 제12조 (개정 제목)',
      '',
      '**①** 첫째 항 신판',
      '**②** 둘째 항 유지',
    ].join('\n'),
  }
  renderChange(titleChanged)
  expect(screen.getByText(/실제 변경 구간:.*조문 제목, 제1항/)).toBeVisible()
  const comparison = screen.getByRole('group', { name: '저장 원문 비교' })
  expect(comparison.textContent).toContain('개정 제목')
  expect(comparison.textContent).toContain('첫째 항 신판')
  expect(comparison.textContent).not.toContain('둘째 항 유지')
})
