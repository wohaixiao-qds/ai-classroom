import type { Node } from '../../api/client'
import { Markdown } from '../../components/Markdown'

function SourceRefs({ labels, onClick }: { labels: string[]; onClick: (label: string) => void }) {
  return <div className="source-ref">出处 {labels.map((label, index) => <span key={label}>
    {index > 0 ? ' · ' : ''}<button onClick={() => onClick(label)}>{label}</button>
  </span>)}</div>
}

export function KnowledgeView({ node, onSourceClick }: {
  node: Node; onSourceClick: (label: string) => void
}) {
  const knowledge = node.knowledge
  if (!knowledge) return <div className="empty-state"><span>✳</span><h3>知识点还没生成</h3><p>先完成本节的资料搜集与生成。</p></div>
  return <div className="knowledge-view">
    <div className="knowledge-intro"><span className="eyebrow">KNOWLEDGE MAP</span><h2>从理解，到能做到</h2>
      <p>先搭好概念，再通过实践把知识变成自己的。</p></div>
    <section className="knowledge-section"><div className="knowledge-section-title"><span className="knowledge-num">01</span><div><span className="eyebrow">FOUNDATION</span><h3>核心概念</h3></div><span className="section-count">{knowledge.concepts.length} 个要点</span></div>
      <div className="knowledge-grid">{knowledge.concepts.map((item, index) => <article className="knowledge-card concept-card" key={`${item.title}-${index}`}>
        <span className="knowledge-card-num">概念 / {String(index + 1).padStart(2, '0')}</span><h4>{item.title}</h4><Markdown onSourceClick={onSourceClick}>{item.body}</Markdown>
      </article>)}</div>
    </section>
    <section className="knowledge-section"><div className="knowledge-section-title"><span className="knowledge-num">02</span><div><span className="eyebrow">DO IT YOURSELF</span><h3>动手实践</h3></div><span className="section-count">{knowledge.practices.length} 个练习</span></div>
      <div className="knowledge-grid">{knowledge.practices.map((item, index) => <article className="knowledge-card practice-card" key={`${item.title}-${index}`}>
        <span className="knowledge-card-num">练习 / {String(index + 1).padStart(2, '0')}</span><h4>{item.title}</h4><Markdown onSourceClick={onSourceClick}>{item.body}</Markdown>
        {item.code && <Markdown onSourceClick={onSourceClick}>{`\n\n\`\`\`python\n${item.code}\n\`\`\``}</Markdown>}
      </article>)}</div>
    </section>
    <section className="knowledge-section"><div className="knowledge-section-title"><span className="knowledge-num">03</span><div><span className="eyebrow">WATCH YOUR STEP</span><h3>生产踩坑</h3></div><span className="section-count">{knowledge.pitfalls.length} 条记录</span></div>
      {knowledge.pitfalls.length ? <div className="insight-list">{knowledge.pitfalls.map(item => <article className="insight-card pitfall-card" key={item.id}>
        <div className="insight-icon">!</div><div><h4>{item.title}</h4><p><b>现象</b>　{item.symptom}</p><p><b>原因</b>　{item.cause}</p><p><b>建议</b>　{item.fix}</p><SourceRefs labels={item.source_ids} onClick={onSourceClick} /></div>
      </article>)}</div> : <div className="reliable-empty"><span>◇</span><div><b>没找到可靠的坑</b><p>资料里没有能核实的生产案例，因此不做猜测。</p></div></div>}
      {(node.dropped?.pitfalls ?? 0) > 0 && <p className="dropped-note">另有 {node.dropped?.pitfalls} 条因为对不上出处没有采用。</p>}
    </section>
    <section className="knowledge-section"><div className="knowledge-section-title"><span className="knowledge-num">04</span><div><span className="eyebrow">FIELD NOTES</span><h3>相关经验</h3></div><span className="section-count">{knowledge.experiences.length} 条建议</span></div>
      {knowledge.experiences.length ? <div className="insight-list">{knowledge.experiences.map(item => <article className="insight-card experience-card" key={item.id}>
        <div className="insight-icon">✳</div><div><h4>{item.title}</h4><p>{item.advice}</p><p className="applies-when">适用于：{item.applies_when}</p><SourceRefs labels={item.source_ids} onClick={onSourceClick} /></div>
      </article>)}</div> : <div className="reliable-empty"><span>◇</span><div><b>没找到可靠的经验</b><p>只整理资料里有依据的建议，不编造经历。</p></div></div>}
      {(node.dropped?.experiences ?? 0) > 0 && <p className="dropped-note">另有 {node.dropped?.experiences} 条因为对不上出处没有采用。</p>}
    </section>
  </div>
}
