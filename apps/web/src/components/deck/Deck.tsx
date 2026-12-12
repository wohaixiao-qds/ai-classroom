import { useEffect, useRef, useState } from 'react'
import type { Node } from '../../api/client'
import { Markdown } from '../Markdown'
import { next, previous, revealBlocks, type DeckPosition } from './deckNav'

export function Deck({ slides, onSourceClick }: {
  slides: NonNullable<Node['slides']>; onSourceClick: (label: string) => void
}) {
  const [position, setPosition] = useState<DeckPosition>({ slide: 0, revealed: 0 })
  const [notes, setNotes] = useState(false)
  const [scale, setScale] = useState(1)
  const [overflow, setOverflow] = useState(false)
  const viewport = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const revealCounts = slides.map(slide => slide.segments.filter(segment => segment.reveal)
    .reduce((count, segment) => count + revealBlocks(segment.markdown).length, 0))
  const move = (direction: 'next' | 'previous') => setPosition(current => direction === 'next'
    ? next(current, revealCounts) : previous(current, revealCounts))

  useEffect(() => {
    const element = viewport.current
    if (!element) return
    const resize = () => setScale(Math.min(element.clientWidth / 1280, 1))
    const observer = new ResizeObserver(resize)
    observer.observe(element)
    resize()
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return
      if (event.target instanceof HTMLElement && (event.target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(event.target.tagName))) return
      if (['ArrowRight', 'PageDown', ' '].includes(event.key)) { event.preventDefault(); move('next') }
      if (['ArrowLeft', 'PageUp'].includes(event.key)) { event.preventDefault(); move('previous') }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [revealCounts.join(',')])

  useEffect(() => {
    const element = content.current
    if (element) setOverflow(element.scrollHeight > element.clientHeight + 1)
  }, [position, slides, scale])

  const slide = slides[position.slide]
  return <section className="deck-wrap">
    <div className="deck-toolbar">
      <span className="micro-label"><span className="live-dot" /> 本节课件</span>
      <button className={`icon-button ${notes ? 'active' : ''}`} onClick={() => setNotes(!notes)}>
        {notes ? '收起讲稿' : '讲稿'}
      </button>
    </div>
    <div className="deck-viewport" ref={viewport}>
      <article className="deck-frame" style={{ transform: `translateX(-50%) scale(${scale})` }}>
        <div className="deck-topline"><span>CLASSROOM / FIELD NOTES</span><span>{String(position.slide + 1).padStart(2, '0')}</span></div>
        <div className="deck-content" ref={content} style={{ minHeight: 0, justifyContent: overflow ? 'flex-start' : 'center' }}>
          {slide?.segments.map((segment, index) => {
            const revealedBefore = slide.segments.slice(0, index).filter(item => item.reveal)
              .reduce((count, item) => count + revealBlocks(item.markdown).length, 0)
            const visibleItems = Math.max(0, position.revealed - revealedBefore)
            return <div key={`${position.slide}-${index}`} className={segment.reveal ? 'reveal-content' : ''}>
              <div className={segment.reveal ? 'reveal-list' : ''}>
                <Markdown onSourceClick={onSourceClick}>{segment.reveal ? revealBlocks(segment.markdown).slice(0, visibleItems).join('\n') : segment.markdown}</Markdown>
              </div>
            </div>
          })}
        </div>
        <div className="deck-footer"><span>一页一个重点 · 逐步验证</span><span>↙ KEEP EXPLORING</span></div>
      </article>
    </div>
    {overflow && <p className="micro-label" role="status">这一页内容较多，可在画框内滚动查看。</p>}
    {notes && <div className="speaker-notes"><span className="micro-label">讲稿 notes</span><p>{slide?.notes || '这一页没有讲稿备注。'}</p></div>}
    <div className="deck-controls">
      <button className="slide-arrow" aria-label="上一页" onClick={() => move('previous')}>←</button>
      <button className="slide-next" onClick={() => move('next')}>
        {position.revealed < (revealCounts[position.slide] ?? 0) ? '展示下一条' : '下一页'} <span>→</span>
      </button>
      <span className="slide-count">{position.slide + 1} <i>/</i> {slides.length}</span>
      <button className="slide-arrow" aria-label="下一页" onClick={() => move('next')}>→</button>
    </div>
  </section>
}
