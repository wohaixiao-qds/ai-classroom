import type { Node } from '../../api/client'
import { Deck } from '../../components/deck/Deck'

export function SlidesView({ node, onSourceClick }: {
  node: Node; onSourceClick: (label: string) => void
}) {
  if (!node.slides) return <div className="empty-state"><span>▤</span><h3>课件还没准备好</h3><p>生成本节后，课件会出现在这里。</p></div>
  return <div className="slides-view"><div className="slides-intro"><div><span className="eyebrow">SLIDEV STYLE · FIELD NOTES</span><h2>本节课件</h2>
    <p>用方向键或下方按钮翻页。按空格也可以继续。</p></div><span className="slides-page-count">{String(node.slides.length).padStart(2, '0')} <small>页</small></span></div>
    <Deck slides={node.slides} onSourceClick={onSourceClick} />
  </div>
}
