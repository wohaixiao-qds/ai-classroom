import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Course } from '../../api/client'

const statusText: Record<string, string> = {
  empty: '待开始', queued: '排队中', working: '正在生成', ready: '已完成', error: '需要重试',
}
const stageText: Record<string, string> = {
  sources: '搜集资料', knowledge: '整理知识点', slides: '制作课件',
}

export function RouteList({ course, onChange }: { course: Course; onChange: () => void }) {
  const research = course.research.filter((item, index, items) => items.findIndex(other => other.url === item.url) === index)
  const [revision, setRevision] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const revise = async () => {
    if (!revision.trim() || busy) return
    if (course.nodes.some(node => node.status === 'ready' || node.stage !== 'sources')) {
      if (!window.confirm('路线中已有节点产出。移出节点时，它的资料、答疑和课件也会一起删除；继续调整吗？')) return
    }
    setBusy(true); setError('')
    try { await api.revise(course.id, revision); setRevision(''); onChange() }
    catch (cause) { setError(cause instanceof Error ? cause.message : '路线调整失败'); onChange() }
    finally { setBusy(false) }
  }
  const generateAll = async () => {
    const pending = course.nodes.filter(node => ['empty', 'error'].includes(node.status)).length
    if (!pending || !window.confirm(`将生成 ${pending} 个节点。每节约 3 次搜索、2 次模型调用，完成一节后继续下一节。`)) return
    setBusy(true); setError('')
    try { await api.generateAll(course.id); onChange() }
    catch (cause) { setError(cause instanceof Error ? cause.message : '排队失败') }
    finally { setBusy(false) }
  }
  return <section className="route-section">
    <div className="route-topline"><div><span className="eyebrow">YOUR CURRICULUM · V{course.route_version}</span><h2>一条为你设计的学习路线</h2>
      <p>按顺序向前，每个节点都可以按你的节奏完成。你可以随时调整。</p></div>
      <button className="secondary-button" disabled={busy || !course.nodes.some(node => ['empty', 'error'].includes(node.status))} onClick={generateAll}>生成全部　↗</button></div>
    {course.route_notice && <div className="notice">◉ {course.route_notice}</div>}
    {course.assumptions.length > 0 && <div className="assumption-strip"><span className="micro-label">路线假设</span>{course.assumptions.map(item => <span className="assumption" key={item}>{item}</span>)}</div>}
    {research.length > 0 && <div className="research-strip"><span>参考网页</span>{research.slice(0, 5).map(item => <a href={item.url} target="_blank" rel="noreferrer" key={item.url}>{item.title} ↗</a>)}</div>}
    <div className="route-list">
      {course.nodes.map((node, index) => <article className={`route-node node-${node.status}`} key={node.key}>
        <div className="node-timeline"><span>{String(index + 1).padStart(2, '0')}</span>{index < course.nodes.length - 1 && <i />}</div>
        <div className="route-node-body"><div className="route-node-header"><div className="route-kind">{node.kind === '实操' ? '⌘ 实践' : '◉ 概念'}</div>
          <span className={`node-status status-${node.status}`}>{node.status === 'working' && <i />} {node.status === 'working' ? stageText[node.stage] : statusText[node.status]}</span></div>
          <h3>{node.title}</h3><p>{node.goal}</p><small>{node.why}</small>
          <div className="node-keywords">{node.keywords.map(keyword => <span key={keyword}>{keyword}</span>)}</div>
          {node.error && <div className="node-error">{node.error}</div>}
          {node.content_stale && <div className="stale-banner">已有内容是按旧目标生成的</div>}
          {node.status === 'ready' ? <Link className="node-action done-action" to={`/courses/${course.id}/nodes/${node.id}`}>进入本节 <span>↗</span></Link>
            : <button className="node-action" disabled={busy || ['queued', 'working'].includes(node.status)}
              onClick={async () => { setBusy(true); setError(''); try {
                if (node.status === 'error') await api.generate(node.id)
                else if (node.stage !== 'sources') await api.generate(node.id, true)
                else await api.generate(node.id)
                onChange()
              } catch (cause) { setError(cause instanceof Error ? cause.message : '生成失败') } finally { setBusy(false) } }}>
                {node.status === 'queued' || node.status === 'working' ? '生成中…' : node.status === 'error' ? '重试此步骤' : node.stage !== 'sources' ? '重新生成' : '开始这一节'} <span>→</span></button>}
        </div>
      </article>)}
    </div>
    <div className="revision-box"><span className="revision-symbol">↗</span><div className="revision-main"><span className="eyebrow">MAKE IT YOURS</span><h3>想调整路线？</h3>
      <p>告诉我加一点什么、删去什么，或重新安排顺序。</p><div className="revision-controls">
        <input value={revision} onChange={event => setRevision(event.target.value)} placeholder="例如：多加一节关于安全性的实践" disabled={busy} />
        <button disabled={busy || !revision.trim()} onClick={() => void revise()}>{busy ? '调整中…' : '调整路线 →'}</button>
      </div>{error && <div className="inline-error">{error}</div>}
    </div></div>
  </section>
}
