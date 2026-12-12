export type DeckPosition = { slide: number; revealed: number }
export function next(position: DeckPosition, revealCounts: number[]): DeckPosition {
  const count = revealCounts[position.slide] ?? 0
  if (position.revealed < count) return { ...position, revealed: position.revealed + 1 }
  if (position.slide >= revealCounts.length - 1) return position
  return { slide: position.slide + 1, revealed: 0 }
}
export function previous(position: DeckPosition, revealCounts: number[]): DeckPosition {
  if (position.revealed > 0) return { ...position, revealed: position.revealed - 1 }
  if (position.slide === 0) return position
  const slide = position.slide - 1
  return { slide, revealed: revealCounts[slide] ?? 0 }
}

// A reveal step is a top-level list item or Markdown block. Indented continuations
// belong to their item; blank lines inside a code fence never introduce a step.
export function revealBlocks(markdown: string): string[] {
  const blocks: string[] = []
  let current: string[] = []
  let fence: string | null = null
  let listItem = false
  let blank = false
  const flush = () => {
    const block = current.join('\n').trimEnd()
    if (block.trim()) blocks.push(block)
    current = []
  }
  for (const line of markdown.split('\n')) {
    const marker = /^(`{3,}|~{3,})/.exec(line)?.[1]
    const startsItem = /^(?:[-+*]|\d+[.)])\s+/.test(line)
    if (!fence && line.trim()) {
      if (startsItem || (blank && (!listItem || !/^\s+/.test(line)))) flush()
      if (!current.length) listItem = startsItem
    }
    current.push(line)
    if (marker) {
      if (!fence) fence = marker
      else if (marker[0] === fence[0] && marker.length >= fence.length) fence = null
    }
    blank = !line.trim() && !fence
  }
  flush()
  return blocks
}
