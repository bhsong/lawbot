import { useId } from 'react'
import { dateLabel } from '@lawbot/ui'
import type { PublicFormChange } from './api-types'

const CHANGE_LABELS = { added: '신설', changed: '변경', removed: '삭제' }

/** List of withholding tax table and form changes for the selected date. */
export function FormChanges({ items }: { items: PublicFormChange[] }) {
  const titleId = useId()
  if (items.length === 0) return null
  return <section className="lc-list lc-form-list" aria-labelledby={titleId}>
    <div className="lc-list-head"><h3 id={titleId} className="lc-form">간이세액표·신고 서식 변경 {items.length}건</h3></div>
    <ul>{items.map(item => <li key={item.id}>
      <strong>{item.title}</strong>
      <p>{item.lawName} · {item.formId} · {CHANGE_LABELS[item.changeType]}</p>
      <p>{item.effectiveOn ? `감지일 기준 · ${dateLabel(item.date)} · 시행일 ${dateLabel(item.effectiveOn)}`
        : `감지일 기준 · 시행일 미확인 · ${dateLabel(item.date)}`}</p>
      <a href={item.sourceUrl} target="_blank" rel="noopener noreferrer">
        {item.changeType === 'removed' ? '종전 서식 원문 ↗' : '공식 원문 ↗'}
      </a>
    </li>)}</ul>
  </section>
}
