import { describe, expect, it } from 'vitest'
import { next, previous, revealBlocks } from './deckNav'

describe('slide reveal navigation', () => {
  it('reveals list items before changing pages and reverses each step', () => {
    const counts = [2, 0]
    expect(next({ slide: 0, revealed: 0 }, counts)).toEqual({ slide: 0, revealed: 1 })
    expect(next({ slide: 0, revealed: 2 }, counts)).toEqual({ slide: 1, revealed: 0 })
    expect(previous({ slide: 1, revealed: 0 }, counts)).toEqual({ slide: 0, revealed: 2 })
  })
  it('stays at both boundaries without resetting revealed items', () => {
    expect(next({ slide: 1, revealed: 2 }, [1, 2])).toEqual({ slide: 1, revealed: 2 })
    expect(previous({ slide: 0, revealed: 0 }, [2, 0])).toEqual({ slide: 0, revealed: 0 })
  })
  it('counts ordered items and keeps nested content with its parent', () => {
    expect(revealBlocks('1. first\n   continuation\n   - nested\n\n2. second')).toEqual([
      '1. first\n   continuation\n   - nested', '2. second',
    ])
  })
  it('treats paragraphs and fenced code as whole blocks', () => {
    expect(revealBlocks('paragraph\ncontinued\n\n```python\na = 1\n\nprint(a)\n```\n\nlast')).toEqual([
      'paragraph\ncontinued', '```python\na = 1\n\nprint(a)\n```', 'last',
    ])
  })
})
