import { useEffect, useState } from 'react'
import { api, type Node, type Source } from '../../api/client'

export function SourcesView({ node, selectedSourceId }: { node: Node; selectedSourceId?: number }) {
  const [expanded, setExpanded] = useState<Record<number, Source>>({})
  const [loading, setLoading] = useState<number | null>(null)
  const toggle = async (source: Source) => {
    if (expanded[source.id]) { setExpanded(current => { const next = { ...current }; delete next[source.id]; return next }); return }
    setLoading(source.id)
    try {
      const detail = await api.source(source.id)
      setExpanded(current => ({ ...current, [source.id]: detail }))
    } catch { setExpanded(current => ({ ...current, [source.id]: { ...source, detail: '暂时无法读取正文。', text: '' } })) }
    finally { setLoading(null) }
  }
  useEffect(() => {
    if (selectedSourceId === undefined || expanded[selectedSourceId]) return
    const source = node.sources.find(item => item.id === selectedSourceId)
    if (!source) return
    setLoading(selectedSourceId)
    void api.source(selectedSourceId).then(detail => {
      setExpanded(current => ({ ...current, [selectedSourceId]: detail }))
      requestAnimationFrame(() => document.getElementById(`source-${source.label}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' }))
    }).catch(() => {
      setExpanded(current => ({ ...current, [selectedSourceId]: { ...source, detail: '暂时无法读取正文。', text: '' } }))
    }).finally(() => setLoading(null))
  }, [expanded, node.sources, selectedSourceId])
  if (!node.sources.length) return <div className="empty-state"><span>⌕</span><h3>还没有搜集到资料</h3><p>本节生成开始后，会在这里展示来源和正文。</p></div>
  const adopted = node.sources.filter(source => source.label)
  const unadopted = node.sources.filter(source => !source.label)
  return <div className="sources-view">
    <div className="sources-intro"><span className="eyebrow">RESEARCH LIBRARY</span><h2>本节资料</h2>
      <p>{adopted.length} 份正文被采用 · {node.sources.length} 个搜索结果</p></div>
    {node.sources.map(source => <article id={source.label ? `source-${source.label}` : undefined} className={`source-card source-${source.status}`} key={source.id}>
      <div className="source-card-main"><div className="source-label">{source.label ?? '—'}<span>{source.label ? '已采用' : '未采用'}</span></div>
        <div className="source-copy"><span className="eyebrow">{({ A: 'A 官方文档', B: 'B 工程社区', C: 'C 其他' } as Record<string, string>)[source.tier || 'C']} · {source.site || 'WEB SOURCE'}{source.published_at ? ` · ${source.published_at}` : ' · 发布日期未知'}</span>
          <h3><a href={source.url} target="_blank" rel="noopener noreferrer">{source.title} <span>↗</span></a></h3>
          <p>{source.snippet || source.detail || '没有摘要。'}</p>
          {!source.label && <p>未采用原因：{source.detail || (source.status === 'ok' ? '已达到本节资料数量上限' : source.status)}</p>}
          <div className="source-meta"><span className={`source-status ${source.status === 'ok' ? 'source-ok' : ''}`}><i />{source.status === 'ok' ? `${source.chars.toLocaleString()} 字 · 正文已获取` : source.status}</span>
            <button onClick={() => void toggle(source)} disabled={loading === source.id}>{loading === source.id ? '读取中…' : expanded[source.id] ? '收起正文 ↑' : '查看正文 ↓'}</button></div>
        </div>
      </div>
      {expanded[source.id] && <div className="source-detail"><div className="source-detail-head"><span className="micro-label">EXTRACTED TEXT</span><span>{source.status === 'ok' ? '网页正文' : '获取状态'}</span></div>
        {source.status === 'ok' ? <pre>{expanded[source.id].text || '没有取得正文。'}</pre> : <p>{source.detail || source.status}</p>}
      </div>}
    </article>)}
    {unadopted.length > 0 && <div className="sources-footnote">未采用的搜索结果仍会保留获取状态，正文不会作为知识点依据。</div>}
  </div>
}
