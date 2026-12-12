import type { CalendarChange } from '@lawbot/ui'
import { isDemoMode, readData, readIndex } from '../site-data'
import type { CalendarSnapshot } from './types'
import type { CalendarMonth, CalendarStatus, ChangePage, HoldPage, PublicDetail, PublicFormChanges, PublicTaxSchedule } from './api-types'
import { demoHolds, loadDemo } from './demo'

const COLLECTION_MAX_AGE_MS = 48 * 60 * 60 * 1000

/** Load the detail of one article change. */
export function loadChange(id: string, signal: AbortSignal): Promise<CalendarChange> {
  return readData<PublicDetail>(signal, 'law-changes', id)
}

/** Load one page of held changes. */
export async function loadHolds(page: number, signal: AbortSignal, demo = false): Promise<HoldPage> {
  if (import.meta.env.DEV && demo) {
    return demoHolds(page, signal)
  }
  const result = await readData<HoldPage>(signal, 'law-holds')
  const page_size = 20
  if (result.items.length !== result.total) throw new Error('Incomplete hold list')
  return { ...result, items: result.items.slice((page - 1) * page_size, page * page_size), page, page_size }
}

/** Load a month of law changes and the collection status (demo data in development). */
export async function loadCalendar(month: string, signal: AbortSignal, includeTax = false): Promise<CalendarSnapshot> {
  if (import.meta.env.DEV && isDemoMode()) {
    return loadDemo(month, signal)
  }
  const [index, { collectedAt, verifiedAt }] = await Promise.all([
    readIndex(signal),
    readData<CalendarStatus>(signal, 'law-calendar', 'status'),
  ])
  const collected = collectedAt && /(?:Z|[+-]\d{2}:\d{2})$/.test(collectedAt) ? Date.parse(collectedAt) : NaN
  const status = {
    collectedAt,
    verifiedAt,
    delayed: !Number.isFinite(collected) || Date.now() - collected > COLLECTION_MAX_AGE_MS,
  }
  if (!index.months.includes(month)) return { changes: [], counts: [], forms: [], demo: false, ...status }
  const [calendar, changes, tax, forms] = await Promise.all([
    readData<CalendarMonth>(signal, 'law-calendar', month),
    readData<ChangePage>(signal, 'law-events', month),
    includeTax ? readData<PublicTaxSchedule>(signal, 'tax-schedule', month).catch(() => null) : undefined,
    readData<PublicFormChanges>(signal, 'form-changes', month).then(result => {
      if (!Array.isArray(result.items)) throw new Error('Invalid form feed')
      return result.items
    }).catch(() => null),
  ])
  if (changes.items.length !== changes.total) throw new Error('Incomplete calendar month')
  return { changes: changes.items, counts: calendar.days, tax, forms, demo: false, ...status }
}

/** Load a month of law changes with the tax schedule. */
export function loadCalendarWithTax(month: string, signal: AbortSignal) {
  return loadCalendar(month, signal, true)
}
