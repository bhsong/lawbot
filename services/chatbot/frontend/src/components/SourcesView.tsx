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

// law.go.kr article text embeds images as raw HTML; the panel shows them as text, never as HTML.
const IMAGE_TAG = /<img\b[^>]*>|<\/img\s*>/gi
const LAW_IMAGE_SRC = /\ssrc="(https?:\/\/www\.law\.go\.kr\/flDownload\.do\?flSeq=\d+)"/i

type ImageTag = { start: number; end: number; node: ReactNode }

function findImageTags(body: string): ImageTag[] {
  return Array.from(body.matchAll(IMAGE_TAG), (m) => {
    const start = m.index
    const end = start + m[0].length
    const src = LAW_IMAGE_SRC.exec(m[0])?.[1]
    let node: ReactNode = null
    if (src) {
      node = (
        <a key={`img-${start}`} href={src} target="_blank" rel="noopener noreferrer">
          [이미지: 원문 보기]
        </a>
      )
    } else if (!m[0].startsWith('</')) {
      node = '[이미지]'
    }
    return { start, end, node }
  })
}

/** Widens a span whose edge falls inside an image tag so the tag is drawn whole. */
function coverTags([start, end]: [number, number], tags: ImageTag[]): [number, number] {
  for (const tag of tags) {
    if (tag.start < start && start < tag.end) start = tag.start
    if (tag.start < end && end < tag.end) end = tag.end
  }
  return [start, end]
}

function renderText(body: string, start: number, end: number, tags: ImageTag[]): ReactNode[] {
  const nodes: ReactNode[] = []
  let cursor = start
  for (const tag of tags) {
    if (tag.start < start || tag.end > end) continue
    if (tag.start > cursor) nodes.push(body.slice(cursor, tag.start))
    nodes.push(tag.node)
    cursor = tag.end
  }
  if (end > cursor) nodes.push(body.slice(cursor, end))
  return nodes
}

/** Draws an article body; highlight offsets index the raw body, image tags included. */
function renderBody(body: string, highlights?: [number, number][]): ReactNode {
  const tags = findImageTags(body)
  const spans = normalizeSpans(
    body.length,
    highlights?.map((span) => coverTags(span, tags)),
  )
  const nodes: ReactNode[] = []
  let cursor = 0
  for (const [start, end] of spans) {
    if (start > cursor) nodes.push(...renderText(body, cursor, start, tags))
    nodes.push(
      <mark key={`${start}-${end}`} className="cite-hl">
        {renderText(body, start, end, tags)}
      </mark>,
    )
    cursor = end
  }
  if (cursor < body.length) nodes.push(...renderText(body, cursor, body.length, tags))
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
