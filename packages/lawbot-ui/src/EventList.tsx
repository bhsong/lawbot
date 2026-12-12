import { useState } from 'react'
import { extractChangedSections, formatChangedLabels } from './diff'
import type { CalendarChange } from './types'

const HAS_CLAUSE = /제\d+[항호]|[가-하]목/

function changedScopeNote(change: CalendarChange): string | null {
  if (HAS_CLAUSE.test(change.article)) return null
  const { hasFocusView, labels } = extractChangedSections(change.before, change.after)
  if (!hasFocusView || labels.length === 0) return null
  return `실제 변경: ${formatChangedLabels(labels, 3)}`
}

/** List of the articles taking effect on the selected date, eight at a time. */
export function EventList({ changes, onOpen }: {
  changes: CalendarChange[]; onOpen: (change: CalendarChange) => void
}) {
  const [limit, setLimit] = useState(8)
  return <section className="lc-list lc-effective" aria-labelledby="lc-effective-title">
    <div className="lc-list-head"><h3 id="lc-effective-title">시행 조문 <span>{changes.length}건</span></h3>
      <p>해당 날짜에 효력이 시작되는 조문 기준</p></div>
    {changes.length === 0 ? <p className="lc-empty">이 날짜에 시행되는 조문이 없습니다.</p>
      : <ul>{changes.slice(0, limit).map((change) => {
        const scopeNote = changedScopeNote(change)
        return <li key={change.id}>
          <button type="button" onClick={() => onOpen(change)}>
            <span className="lc-item-title">{change.lawName} <span>{change.article}</span></span>
            {scopeNote && <span className="lc-item-scope">{scopeNote}</span>}
            <span className="lc-summary">{change.summary}</span>
            <span className="lc-item-status"><span aria-hidden="true">↗</span></span>
          </button>
        </li>
      })}</ul>}
    {changes.length > limit && <button className="lc-more" type="button" onClick={() => setLimit(limit + 8)}>
      시행 조문 더 보기 ({limit}/{changes.length})
    </button>}
  </section>
}
