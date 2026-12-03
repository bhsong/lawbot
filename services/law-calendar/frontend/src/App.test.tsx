import { render, screen } from '@testing-library/react'
import App from './App'

afterEach(() => window.history.replaceState(null, '', '/'))

test('legacy ERP links show only the calendar without loading ERP feeds', async () => {
  const fetch = vi.fn(async (path: string) => Response.json(path.endsWith('months.json')
    ? { months: [], erpRuleDates: [] } : { state: 'missing' }))
  vi.stubGlobal('fetch', fetch)
  try {
    window.history.replaceState(null, '', '/#erp')
    render(<App />)
    expect(screen.queryByRole('tab', { name: 'ERP 자료' })).not.toBeInTheDocument()
    expect(screen.getByRole('tab', { name: '법령 캘린더' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('heading', { level: 1, name: '법령 변경 캘린더' })).toBeInTheDocument()
    expect(window.location.hash).toBe('')
    expect(screen.getByRole('complementary', { name: '기관별 최신 소식' })).toBeInTheDocument()
    expect(fetch.mock.calls.some(([path]) => /erp-updates|erp-rules/.test(path))).toBe(false)
  } finally {
    vi.unstubAllGlobals()
  }
})
