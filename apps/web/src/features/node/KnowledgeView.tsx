import type { Node } from '../../api/client'
import { Markdown } from '../../components/Markdown'

function SourceRefs({ labels, onClick }: { labels: string[]; onClick: (label: string) => void }) {
  return <div className="source-ref">出处 {labels.map((label, index) => <span key={label}>
    {index > 0 ? ' · ' : ''}<button onClick={() => onClick(label)}>{label}</button>
  </span>)}</div>
}

function Evidence({ node, item, onClick }: { node: Node; item: { evidence_ids?: string[]; valid?: boolean | null; review_verdict?: string; review_reason?: string }; onClick: (label: string) => void }) {
  const ids = item.evidence_ids ?? []
  return <div className="source-ref">
    <p>程序校验：{item.valid ? '当前引文、哈希、偏移与来源门槛通过' : node.legacy ? '旧版内容，无证据链' : '依据已失效，请重新生成'}</p>
    <p>机器语义复核：{node.review?.status === 'unavailable' ? '未完成（已接受降级）' : !node.legacy && node.review?.status === 'ok' && item.review_verdict === 'supported' ? 'supported' : '未复核'}{!node.legacy && node.review?.status === 'ok' && item.review_reason && ` · ${item.review_reason}`}</p>
    {ids.length > 0 && <details><summary>展开 {ids.length} 条依据</summary>{ids.map(id => {
      const evidence = node.evidence?.[id]
      return evidence ? <blockquote key={id}><button onClick={() => onClick(evidence.source_label)}>{id} · {evidence.source_label}</button>
        <p>{evidence.quote}</p><small>偏移 {evidence.quote_start}–{evidence.quote_end} · {evidence.tier} · {evidence.published_at || '发布日期未知'} · {evidence.valid ? '引文有效' : `失效：${evidence.reason}`}</small>
        <div style={{ overflowWrap: 'anywhere' }}>快照 SHA-256：{evidence.source_hash}</div></blockquote> : <p key={id}>{id} 记录缺失</p>
    })}</details>}
  </div>
}

export function KnowledgeView({ node, onSourceClick }: {
  node: Node; onSourceClick: (label: string) => void
}) {
  const knowledge = node.knowledge
  if (!knowledge) return <div className="empty-state"><span>✳</span><h3>知识点还没生成</h3><p>先完成本节的资料搜集与生成。</p></div>
  return <div className="knowledge-view">
    <div className="knowledge-intro"><span className="eyebrow">KNOWLEDGE MAP</span><h2>从理解，到能做到</h2>
      <p>先搭好概念，再通过实践把知识变成自己的。</p></div>
    <div className="notice">程序证据校验与机器语义判断分别记录。引用、快照哈希及复核输入哈希不证明事实一定正确。
      {node.review?.status === 'ok' && <p>机器复核：{node.review.reviewer} · {node.review.reviewed_at}。{Object.entries(node.review.counts ?? {}).map(([key, value]) => `${key} ${value}`).join(' · ')}</p>}
      {node.review?.status === 'unavailable' && <p>语义复核未完成，当前仅通过逐字引文校验。</p>}
      {node.legacy && <p>{node.legacy_reason || '旧版内容，无证据链'}</p>}
      <p>程序过滤计数：{Object.entries(node.dropped ?? {}).map(([key, value]) => `${key} ${value}`).join(' · ') || '无记录'}</p>
    </div>
    <section className="knowledge-section"><div className="knowledge-section-title"><span className="knowledge-num">01</span><div><span className="eyebrow">FOUNDATION</span><h3>核心概念</h3></div><span className="section-count">{knowledge.concepts.length} 个要点</span></div>
      <div className="knowledge-grid">{knowledge.concepts.map((item, index) => <article className="knowledge-card concept-card" key={`${item.title}-${index}`}>
        <span className="knowledge-card-num">概念 / {String(index + 1).padStart(2, '0')}</span><h4>{item.title}</h4><Markdown onSourceClick={onSourceClick}>{item.body}</Markdown>
        {([['前置', item.prerequisites], ['边界', item.boundaries], ['取舍', item.tradeoffs], ['内部', item.internals]] as const).filter(([, value]) => value).map(([label, value]) => <p key={label}><b>{label}</b>：{value}</p>)}
        <Evidence node={node} item={item} onClick={onSourceClick} />
      </article>)}</div>
    </section>
    <section className="knowledge-section"><div className="knowledge-section-title"><span className="knowledge-num">02</span><div><span className="eyebrow">DO IT YOURSELF</span><h3>动手实践</h3></div><span className="section-count">{knowledge.practices.length} 个练习</span></div>
      <div className="knowledge-grid">{knowledge.practices.map((item, index) => <article className="knowledge-card practice-card" key={`${item.title}-${index}`}>
        <span className="knowledge-card-num">练习 / {String(index + 1).padStart(2, '0')}</span><h4>{item.title}</h4><Markdown onSourceClick={onSourceClick}>{item.body}</Markdown>
        {item.code && <Markdown onSourceClick={onSourceClick}>{`\n\n\`\`\`python\n${item.code}\n\`\`\``}</Markdown>}
        {item.verify && <p>验证：{item.verify}</p>}<Evidence node={node} item={item} onClick={onSourceClick} />
      </article>)}</div>
    </section>
    <section className="knowledge-section"><div className="knowledge-section-title"><span className="knowledge-num">03</span><div><span className="eyebrow">WATCH YOUR STEP</span><h3>生产踩坑</h3></div><span className="section-count">{knowledge.pitfalls.length} 条记录</span></div>
      {knowledge.pitfalls.length ? <div className="insight-list">{knowledge.pitfalls.map(item => <article className="insight-card pitfall-card" key={item.id}>
        <div className="insight-icon">!</div><div><h4>{item.title}</h4><p><b>现象</b>　{item.symptom}</p><p><b>原因</b>　{item.cause}</p><p><b>建议</b>　{item.fix}</p><SourceRefs labels={item.source_ids} onClick={onSourceClick} /><Evidence node={node} item={item} onClick={onSourceClick} /></div>
      </article>)}</div> : <div className="reliable-empty"><span>◇</span><div><b>没找到可靠的坑</b><p>资料里没有能核实的生产案例，因此不做猜测。</p></div></div>}
      {(node.dropped?.pitfalls ?? 0) > 0 && <p className="dropped-note">另有 {node.dropped?.pitfalls} 条因为对不上出处没有采用。</p>}
    </section>
    <section className="knowledge-section"><div className="knowledge-section-title"><span className="knowledge-num">04</span><div><span className="eyebrow">FIELD NOTES</span><h3>相关经验</h3></div><span className="section-count">{knowledge.experiences.length} 条建议</span></div>
      {knowledge.experiences.length ? <div className="insight-list">{knowledge.experiences.map(item => <article className="insight-card experience-card" key={item.id}>
        <div className="insight-icon">✳</div><div><h4>{item.title}</h4><p>{item.advice}</p><p className="applies-when">适用于：{item.applies_when}</p><SourceRefs labels={item.source_ids} onClick={onSourceClick} /><Evidence node={node} item={item} onClick={onSourceClick} /></div>
      </article>)}</div> : <div className="reliable-empty"><span>◇</span><div><b>没找到可靠的经验</b><p>只整理资料里有依据的建议，不编造经历。</p></div></div>}
      {(node.dropped?.experiences ?? 0) > 0 && <p className="dropped-note">另有 {node.dropped?.experiences} 条因为对不上出处没有采用。</p>}
    </section>
  </div>
}
