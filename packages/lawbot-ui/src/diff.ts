export type DiffSegment = { text: string; changed: boolean }

export type ChangedSections = {
  hasFocusView: boolean
  labels: string[]
  focusedBefore: string
  focusedAfter: string
}

const CIRCLED = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚㉛㉜㉝㉞㉟㊱㊲㊳㊴㊵㊶㊷㊸㊹㊺㊻㊼㊽㊾㊿'
const HEADER_RE = /^#{1,6}[ \t]+/
const PARA_RE = /^(?:\*\*)?([①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚㉛㉜㉝㉞㉟㊱㊲㊳㊴㊵㊶㊷㊸㊹㊺㊻㊼㊽㊾㊿])(?:\*\*)?(?=[ \t\r\n]|$)/
const ITEM_RE = /^(?: {2}|)([1-9]\d*(?:의[1-9]\d*)?)\\?\.[ \t]+/
const SUBITEM_RE = /^(?: {4}|)([가-하])\\?\.[ \t]+/
const ANNOTATION_RE = /[ \t]+<(?:개정|신설|전문개정|제목개정)[ \t]+\d{4}\.[ \t]*\d{1,2}\.[ \t]*\d{1,2}\.?(?:,[ \t]*\d{4}\.[ \t]*\d{1,2}\.[ \t]*\d{1,2}\.?)*>[ \t]*/g

function splitLines(text: string): string[] {
  if (!text) return []
  return text.match(/[^\n]*\n|[^\n]+/g) ?? [text]
}

function tokenize(text: string): string[] {
  return text.match(/[가-힣A-Za-z0-9]+|\s+|./gu) ?? []
}

function lcsMatches(a: string[], b: string[]): Array<[number, number]> {
  const n = a.length
  const m = b.length
  if (n === 0 || m === 0) return []
  const dp = new Int32Array((n + 1) * (m + 1))
  const stride = m + 1
  for (let i = n - 1; i >= 0; i--) {
    const row = i * stride
    const nextRow = (i + 1) * stride
    for (let j = m - 1; j >= 0; j--) {
      if (a[i] === b[j]) {
        dp[row + j] = dp[nextRow + j + 1] + 1
      } else {
        const down = dp[nextRow + j]
        const right = dp[row + j + 1]
        dp[row + j] = down >= right ? down : right
      }
    }
  }
  const pairs: Array<[number, number]> = []
  let i = 0
  let j = 0
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      pairs.push([i, j])
      i++
      j++
    } else if (dp[(i + 1) * stride + j] >= dp[i * stride + j + 1]) {
      i++
    } else {
      j++
    }
  }
  return pairs
}

function pushSegment(out: DiffSegment[], text: string, changed: boolean) {
  if (!text) return
  const prev = out[out.length - 1]
  if (prev && prev.changed === changed) prev.text += text
  else out.push({ text, changed })
}

function charTrimmedDiff(text: string, other: string, out: DiffSegment[]) {
  const chars = Array.from(text)
  const ref = Array.from(other)
  let start = 0
  let end = chars.length
  let refEnd = ref.length
  while (start < end && start < refEnd && chars[start] === ref[start]) start++
  while (end > start && refEnd > start && chars[end - 1] === ref[refEnd - 1]) {
    end--
    refEnd--
  }
  pushSegment(out, chars.slice(0, start).join(''), false)
  pushSegment(out, chars.slice(start, end).join(''), true)
  pushSegment(out, chars.slice(end).join(''), false)
}

function inlineDiff(text: string, other: string, out: DiffSegment[]) {
  if (text === other) {
    pushSegment(out, text, false)
    return
  }
  if (!other) {
    pushSegment(out, text, true)
    return
  }
  const aTokens = tokenize(text)
  const bTokens = tokenize(other)
  let prefix = 0
  let aEnd = aTokens.length
  let bEnd = bTokens.length
  while (prefix < aEnd && prefix < bEnd && aTokens[prefix] === bTokens[prefix]) prefix++
  while (aEnd > prefix && bEnd > prefix && aTokens[aEnd - 1] === bTokens[bEnd - 1]) {
    aEnd--
    bEnd--
  }
  const prefixText = aTokens.slice(0, prefix).join('')
  const suffixText = aTokens.slice(aEnd).join('')
  const aMid = aTokens.slice(prefix, aEnd)
  const bMid = bTokens.slice(prefix, bEnd)
  pushSegment(out, prefixText, false)
  if (aMid.length === 0) {
    // Nothing left in text for this region.
  } else if (bMid.length === 0) {
    pushSegment(out, aMid.join(''), true)
  } else if (aMid.length * bMid.length <= 250_000) {
    const matches = lcsMatches(aMid, bMid).filter(([ai]) => /[가-힣A-Za-z0-9]/.test(aMid[ai]))
    if (matches.length === 0) {
      charTrimmedDiff(aMid.join(''), bMid.join(''), out)
    } else {
      let aCur = 0
      let bCur = 0
      for (const [ai, bi] of matches) {
        if (ai > aCur) {
          const aChunk = aMid.slice(aCur, ai).join('')
          const bChunk = bMid.slice(bCur, bi).join('')
          if (bChunk) charTrimmedDiff(aChunk, bChunk, out)
          else pushSegment(out, aChunk, true)
        }
        pushSegment(out, aMid[ai], false)
        aCur = ai + 1
        bCur = bi + 1
      }
      if (aCur < aMid.length) {
        const aChunk = aMid.slice(aCur).join('')
        const bChunk = bMid.slice(bCur).join('')
        if (bChunk) charTrimmedDiff(aChunk, bChunk, out)
        else pushSegment(out, aChunk, true)
      }
    }
  } else {
    charTrimmedDiff(aMid.join(''), bMid.join(''), out)
  }
  pushSegment(out, suffixText, false)
}

/** Compute line- and token-level diff segments for `text` compared against `other`, preserving every code point. */
export function diffSegments(text: string, other: string): DiffSegment[] {
  if (!text) return []
  if (!other) return [{ text, changed: true }]
  if (text === other) return [{ text, changed: false }]

  const aLines = splitLines(text)
  const bLines = splitLines(other)
  let prefix = 0
  let aEnd = aLines.length
  let bEnd = bLines.length
  while (prefix < aEnd && prefix < bEnd && aLines[prefix] === bLines[prefix]) prefix++
  while (aEnd > prefix && bEnd > prefix && aLines[aEnd - 1] === bLines[bEnd - 1]) {
    aEnd--
    bEnd--
  }

  const out: DiffSegment[] = []
  pushSegment(out, aLines.slice(0, prefix).join(''), false)
  const aMid = aLines.slice(prefix, aEnd)
  const bMid = bLines.slice(prefix, bEnd)

  if (aMid.length * bMid.length <= 160_000) {
    const matches = lcsMatches(aMid, bMid)
    let aCur = 0
    let bCur = 0
    for (const [ai, bi] of matches) {
      if (ai > aCur) {
        inlineDiff(aMid.slice(aCur, ai).join(''), bMid.slice(bCur, bi).join(''), out)
      }
      pushSegment(out, aMid[ai], false)
      aCur = ai + 1
      bCur = bi + 1
    }
    if (aCur < aMid.length) {
      inlineDiff(aMid.slice(aCur).join(''), bMid.slice(bCur).join(''), out)
    }
  } else {
    inlineDiff(aMid.join(''), bMid.join(''), out)
  }

  pushSegment(out, aLines.slice(aEnd).join(''), false)
  return out
}

type Section = {
  key: string
  label: string
  text: string
  isIntro: boolean
}

function formatItemLabel(raw: string): string {
  const parts = raw.split('의')
  return parts.length > 1 ? `제${parts[0]}호의${parts.slice(1).join('의')}` : `제${raw}호`
}

function parseSections(text: string): Section[] {
  const lines = splitLines(text)
  const sections: Section[] = []
  let para = 0
  let item = ''
  let subitem = ''
  let currentKey = 'intro'
  let currentLabel = '본문'
  let currentIsIntro = true
  let buf: string[] = []
  let startedBody = false

  function flush() {
    const joined = buf.join('').trim()
    if (joined) {
      sections.push({ key: currentKey, label: currentLabel, text: joined, isIntro: currentIsIntro })
    }
    buf = []
  }

  for (const line of lines) {
    if (!startedBody && HEADER_RE.test(line)) {
      const trimmed = line.trim()
      if (trimmed) {
        sections.push({ key: 'header', label: '조문 제목', text: trimmed, isIntro: false })
      }
      continue
    }
    const pm = PARA_RE.exec(line)
    const im = !pm ? ITEM_RE.exec(line) : null
    const sm = !pm && !im && item ? SUBITEM_RE.exec(line) : null

    if (pm) {
      flush()
      startedBody = true
      para = CIRCLED.indexOf(pm[1]) + 1
      item = ''
      subitem = ''
      currentKey = `p:${para}`
      currentLabel = `제${para}항`
      currentIsIntro = false
      buf.push(line)
    } else if (im) {
      flush()
      startedBody = true
      item = im[1]
      subitem = ''
      currentKey = `p:${para}|i:${item}`
      currentLabel = (para ? `제${para}항 ` : '') + formatItemLabel(item)
      currentIsIntro = false
      buf.push(line)
    } else if (sm) {
      flush()
      startedBody = true
      subitem = sm[1]
      currentKey = `p:${para}|i:${item}|s:${subitem}`
      currentLabel = `${para ? `제${para}항 ` : ''}${formatItemLabel(item)} ${subitem}목`
      currentIsIntro = false
      buf.push(line)
    } else {
      if (line.trim()) startedBody = true
      buf.push(line)
    }
  }
  flush()
  return sections
}

function normalizeForSubstantiveCompare(text: string): string {
  return text.replace(ANNOTATION_RE, '').replace(/\s+/g, ' ').trim()
}

/** Extract only the changed clauses/paragraphs when an article also contains unchanged clauses. */
export function extractChangedSections(before: string | null, after: string | null): ChangedSections {
  if (!before || !after) {
    return { hasFocusView: false, labels: [], focusedBefore: before ?? '', focusedAfter: after ?? '' }
  }
  const oldSections = parseSections(before)
  const newSections = parseSections(after)
  const oldBodyCount = oldSections.filter((s) => s.key !== 'header').length
  const newBodyCount = newSections.filter((s) => s.key !== 'header').length
  if (oldBodyCount <= 1 && newBodyCount <= 1) {
    return { hasFocusView: false, labels: [], focusedBefore: before, focusedAfter: after }
  }

  const oldMap = new Map<string, Section>()
  const newMap = new Map<string, Section>()
  const order: string[] = []
  for (const s of oldSections) {
    if (!oldMap.has(s.key)) {
      oldMap.set(s.key, s)
      order.push(s.key)
    }
  }
  for (const s of newSections) {
    if (!newMap.has(s.key)) {
      newMap.set(s.key, s)
      if (!oldMap.has(s.key)) order.push(s.key)
    }
  }

  const changedKeys = new Set<string>()
  const substantiveKeys = new Set<string>()
  for (const key of order) {
    const o = oldMap.get(key)
    const n = newMap.get(key)
    if (!o || !n) {
      changedKeys.add(key)
      substantiveKeys.add(key)
      continue
    }
    if (o.text !== n.text) {
      changedKeys.add(key)
      if (normalizeForSubstantiveCompare(o.text) !== normalizeForSubstantiveCompare(n.text)) {
        substantiveKeys.add(key)
      }
    }
  }

  const selectedKeys = new Set(substantiveKeys.size > 0 ? substantiveKeys : changedKeys)
  const unchangedCount = order.filter((k) => k !== 'header' && !selectedKeys.has(k)).length
  if (selectedKeys.size === 0 || unchangedCount === 0) {
    return { hasFocusView: false, labels: [], focusedBefore: before, focusedAfter: after }
  }

  function collectSide(sections: Section[]): string {
    const parts: string[] = []
    let omitted = false
    for (const sec of sections) {
      if (!selectedKeys.has(sec.key)) {
        if (parts.length > 0) omitted = true
        continue
      }
      if (omitted) {
        parts.push('…')
        omitted = false
      }
      parts.push(sec.text)
    }
    return parts.join('\n\n')
  }

  const labels: string[] = []
  for (const sec of newSections) {
    if (selectedKeys.has(sec.key) && !labels.includes(sec.label)) labels.push(sec.label)
  }
  for (const sec of oldSections) {
    if (selectedKeys.has(sec.key) && !newMap.has(sec.key) && !labels.includes(sec.label)) labels.push(sec.label)
  }

  return {
    hasFocusView: true,
    labels,
    focusedBefore: collectSide(oldSections),
    focusedAfter: collectSide(newSections),
  }
}

/** Join changed labels, summarizing the rest as '외 N건' beyond `max`. */
export function formatChangedLabels(labels: string[], max = 4): string {
  if (labels.length === 0) return ''
  if (labels.length <= max) return labels.join(', ')
  return `${labels.slice(0, max).join(', ')} 외 ${labels.length - max}건`
}
