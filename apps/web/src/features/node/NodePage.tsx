import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, type Node } from '../../api/client'
import { KnowledgeView } from './KnowledgeView'
import { SlidesView } from './SlidesView'
import { SourcesView } from './SourcesView'
import { TutorChat } from './TutorChat'

const tabs = [
  ['knowledge', '知识点', '◈'], ['slides', '课件', '▤'], ['tutor', '答疑', '✳'], ['sources', '资料', '⌕'],
] as const
type Tab = typeof tabs[number][0]

export function NodePage() {
  const { courseId, nodeId } = useParams()
  const id = Number(nodeId)
  const [node, setNode] = useState<Node | null>(null)
  const [tab, setTab] = useState<Tab>('knowledge')
  const [selectedSourceId, setSelectedSourceId] = useState<number | undefined>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const refresh = useCallback(() => api.node(id).then(setNode).catch(cause =>
    setError(cause instanceof Error ? cause.message : '读取本节失败')), [id])
  useEffect(() => { refresh() }, [refresh])
  useEffect(() => {
    if (!node || !['queued', 'working'].includes(node.status)) return
    const timer = window.setInterval(refresh, 900)
    return () => window.clearInterval(timer)
  }, [node?.status, refresh])
  if (!node) return <div className="loading-panel">{error || '正在打开这一节…'}</div>
  const generate = async (fresh: boolean) => {
    if (fresh && !window.confirm('重新生成会清空本节的资料、知识点、课件和答疑记录。确定继续吗？')) return
    setBusy(true); setError('')
    try { await api.generate(id, fresh); await refresh() }
    catch (cause) { setError(cause instanceof Error ? cause.message : '排队失败') }
    finally { setBusy(false) }
  }
  const openSource = (label: string) => {
    const source = node.sources.find(item => item.label === label)
    if (!source) return
    setSelectedSourceId(source.id)
    setTab('sources')
  }
  return <div className="node-page page-enter">
    <div className="breadcrumb"><Link to="/">我的学习</Link><b>/</b><Link to={`/courses/${courseId}`}>学习路线</Link><b>/</b><strong>{node.title}</strong></div>
    <header className="node-hero"><div className="node-hero-copy"><span className="eyebrow"><span className="live-dot" /> LEARNING UNIT {String(node.position + 1).padStart(2, '0')}</span>
      <h1>{node.title}</h1><p>{node.goal}</p><div className="node-hero-meta"><span>{node.kind === '实操' ? '⌘ 实践节点' : '◉ 概念节点'}</span><span>约 40 分钟</span>{node.keywords.slice(0, 4).map(word => <i key={word}>{word}</i>)}</div>
    </div><div className="node-hero-action">{node.status === 'ready' ? <button className="secondary-button" disabled={busy} onClick={() => void generate(true)}>↻ 重新生成</button>
      : <button className="primary-button" disabled={busy || ['queued', 'working'].includes(node.status)} onClick={() => void generate(false)}>{node.status === 'queued' || node.status === 'working' ? '生成中…' : node.status === 'error' ? '重试生成' : '生成本节内容 →'}</button>}
      {node.content_stale && <small className="hero-stale">已有内容是按旧目标生成的</small>}</div></header>
    {node.status === 'queued' || node.status === 'working' ? <div className="generation-progress">
      <span className="progress-orbit">✳</span><div><span className="eyebrow">CLASSROOM IN SESSION</span><h3>{node.status === 'queued' ? '正在等待开始…' : ({ sources: '正在搜集资料', knowledge: '正在整理知识点', slides: '正在制作课件' } as Record<string, string>)[node.stage] ?? '正在准备内容'}</h3>
        <p>资料搜集 <i className={node.stage === 'sources' ? 'step-active' : 'step-done'}>●</i>　知识点 <i className={node.stage === 'knowledge' ? 'step-active' : node.stage === 'slides' ? 'step-done' : ''}>●</i>　课件 <i className={node.stage === 'slides' ? 'step-active' : ''}>●</i></p></div>
      <span className="progress-pulse"><i /><i /><i /></span></div> : null}
    {error && <div className="notice error-notice">{error}</div>}
    {node.status === 'error' && node.error && <div className="node-error-panel"><span>!</span><div><b>这一节还没准备好</b><p>{node.error}</p><button onClick={() => void generate(false)}>从上次失败步骤重试 →</button></div></div>}
    <nav className="node-tabs" aria-label="本节内容">{tabs.map(([key, label, icon]) => <button onClick={() => setTab(key)} className={tab === key ? 'selected' : ''} key={key}>
      <span>{icon}</span>{label}{key === 'sources' && node.sources.length ? <small>{node.sources.length}</small> : null}
    </button>)}</nav>
    <div className={`node-tab-content tab-${tab}`}>
      {tab === 'knowledge' && <KnowledgeView node={node} onSourceClick={openSource} />}
      {tab === 'slides' && <SlidesView node={node} onSourceClick={openSource} />}
      {tab === 'tutor' && <TutorChat node={node} />}
      {tab === 'sources' && <SourcesView node={node} selectedSourceId={selectedSourceId} />}
    </div>
  </div>
}
