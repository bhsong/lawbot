import type { ReactNode } from 'react'
import type { Sources } from '../types'

/** Number of articles in the sources panel. */
export function countSources(s?: Sources) {
  return s ? s.groups.reduce((n, g) => n + g.items.length, 0) : 0
}

function normalizeSpans(length: number, spans?: [number, number][]): [number, number][] {
  if (!spans || spans.length === 0 || length <= 0) return []
  const clamped: [number, number][] = []
  for (const [rawStart, rawEnd] of spans) {
    const start = Math.max(0, Math.min(length, rawStart))
    const end = Math.max(0, Math.min(length, rawEnd))
    if (end > start) clamped.push([start, end])
  }
  clamped.sort((a, b) => a[0] - b[0] || a[1] - b[1])
  const merged: [number, number][] = []
  for (const span of clamped) {
    const prev = merged[merged.length - 1]
    if (prev && span[0] <= prev[1]) prev[1] = Math.max(prev[1], span[1])
    else merged.push([span[0], span[1]])
  }
  return merged
}

function renderBody(body: string, highlights?: [number, number][]): ReactNode {
  const spans = normalizeSpans(body.length, highlights)
  if (spans.length === 0) return body
  const nodes: ReactNode[] = []
  let cursor = 0
  for (const [start, end] of spans) {
    if (start > cursor) nodes.push(body.slice(cursor, start))
    nodes.push(
      <mark key={`${start}-${end}`} className="cite-hl">
        {body.slice(start, end)}
      </mark>,
    )
    cursor = end
  }
  if (cursor < body.length) nodes.push(body.slice(cursor))
  return nodes
}

/** Article cards: cited ones open, retrieved-only ones folded (grouping decided by the server). */
export function SourcesView({ title, sources }: { title: string; sources?: Sources }) {
  return (
    <div className="sources" data-testid="lawbot-sources">
      <h2>{title}</h2>
      {!sources ? (
        <p className="muted">질문하면 답변의 근거가 된 조문이 여기에 표시됩니다.</p>
      ) : (
        sources.groups.map((g, gi) => (
          <section key={`${gi}-${g.label}`} aria-label={g.label ?? '검색된 조문'}>
            {g.label && <h3>{g.label}</h3>}
            {g.items.map((it) => (
              <details key={`${g.label}-${it.title}`} className="card" open={g.open} data-testid="source-card">
                <summary>
                  <span className="card-title">{it.title}</span>
                  <span className="scores">{it.scores}</span>
                </summary>
                <p className="body">{renderBody(it.body, it.highlights)}</p>
              </details>
            ))}
          </section>
        ))
      )}
    </div>
  )
}
