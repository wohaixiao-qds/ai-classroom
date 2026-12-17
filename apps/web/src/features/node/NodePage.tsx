import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, apiErrorMessage, type Node } from '../../api/client'
import { KnowledgeView } from './KnowledgeView'
import { SlidesView } from './SlidesView'
import { SourcesView } from './SourcesView'
import { TutorChat } from './TutorChat'

const tabs = [
  ['knowledge', '知识点', '◈'], ['slides', '课件', '▤'], ['tutor', '答疑', '✳'], ['sources', '资料', '⌕'],
] as const
type Tab = typeof tabs[number][0]
const phaseText: Record<string, string> = {
  sources: '正在搜集资料', writing: '正在编写知识初稿', review: '正在逐条语义复核',
  supplement: '正在补写', supplement_review: '正在逐条再复核', slides: '正在制作课件',
}

export function NodePage() {
  const { courseId, nodeId } = useParams()
  const id = Number(nodeId)
  const [node, setNode] = useState<Node | null>(null)
  const [tab, setTab] = useState<Tab>('knowledge')
  const [selectedSourceId, setSelectedSourceId] = useState<number | undefined>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [readError, setReadError] = useState('')
  const [stale, setStale] = useState(false)
  const [readFailures, setReadFailures] = useState(0)
  const [refreshing, setRefreshing] = useState(false)
  const refresh = useCallback(async () => {
    setRefreshing(true)
    try {
      const result = await api.node(id)
      setNode(result)
      setReadError('')
      setStale(false)
      setReadFailures(0)
    } catch (cause) {
      setReadError(apiErrorMessage(cause, '读取本节失败'))
      setStale(true)
      setReadFailures(count => count + 1)
    } finally {
      setRefreshing(false)
    }
  }, [id])
  useEffect(() => { refresh() }, [refresh])
  useEffect(() => {
    if (refreshing || (!stale && node && !['queued', 'working'].includes(node.status))) return
    if (stale && readFailures >= 5) return
    const delay = node && !stale ? 900 : Math.min(30_000, 1_000 * 2 ** Math.max(0, readFailures - 1))
    const timer = window.setTimeout(() => { void refresh() }, delay)
    return () => window.clearTimeout(timer)
  }, [node?.status, readFailures, refresh, refreshing, stale])
  if (!node) return <div className="loading-panel">
    <span>{readError || '正在打开这一节…'}</span>
    {stale && <button className="secondary-button" disabled={refreshing} onClick={() => void refresh()}>
      {refreshing ? '读取中…' : '重新读取'}
    </button>}
  </div>
  const generate = async (fresh: boolean, refreshSources = false, sourceUrl?: string) => {
    if (fresh && !window.confirm('重新生成会清空本节的资料、知识点、课件和答疑记录。确定继续吗？')) return
    setBusy(true); setError('')
    try { await api.generate(id, fresh, refreshSources, sourceUrl); await refresh() }
    catch (cause) {
      setError(apiErrorMessage(cause, '排队失败'))
      await refresh()
    }
    finally { setBusy(false) }
  }
  const openSource = (label: string) => {
    const source = node.sources.find(item => item.label === label)
    if (!source) return
    setSelectedSourceId(source.id)
    setTab('sources')
  }
  const progress = node.generation_progress
  const progressTitle = node.status === 'queued' ? '正在等待开始…' :
    progress && phaseText[progress.phase]
      ? `${phaseText[progress.phase]}${progress.round ? `（第 ${progress.round}/2 轮）` : ''}`
      : ({ sources: '正在搜集资料', knowledge: '正在整理知识点', slides: '正在制作课件' } as Record<string, string>)[node.stage] ?? '正在准备内容'
  return <div className="node-page page-enter">
    <div className="breadcrumb"><Link to="/">我的学习</Link><b>/</b><Link to={`/courses/${courseId}`}>学习路线</Link><b>/</b><strong>{node.title}</strong></div>
    <header className="node-hero"><div className="node-hero-copy"><span className="eyebrow"><span className="live-dot" /> LEARNING UNIT {String(node.position + 1).padStart(2, '0')}</span>
      <h1>{node.title}</h1><p>{node.goal}</p><div className="node-hero-meta"><span>{node.kind === '实操' ? '⌘ 实践节点' : '◉ 概念节点'}</span><span>当前深度：{node.current_depth} · 内容深度：{node.depth || '旧版未记录'}</span>{node.keywords.slice(0, 4).map(word => <i key={word}>{word}</i>)}</div>
    </div><div className="node-hero-action">{node.status === 'ready' ? <button className="secondary-button" disabled={busy} onClick={() => void generate(true)}>↻ 重新生成</button>
      : <button className="primary-button" disabled={busy || ['queued', 'working'].includes(node.status)} onClick={() => void generate(false)}>{node.status === 'queued' || node.status === 'working' ? '生成中…' : node.status === 'error' ? '重试生成' : '生成本节内容 →'}</button>}
      {node.content_stale && <small className="hero-stale">已有内容是按旧目标或深度生成的，请重新生成</small>}</div></header>
    {node.legacy && <div className="notice">{node.legacy_reason || '旧版内容，无证据链'}。旧版课件仍可阅读，不参与答疑依据。</div>}
    {node.review?.status === 'unavailable' && <div className="notice">语义复核未完成，当前仅通过逐字引文校验。{node.review.reason}</div>}
    {node.evidence && Object.values(node.evidence).some(item => item.valid === false) && <div className="notice">依据已失效，请重新生成；答疑仅使用当前有效知识点。</div>}
    {stale && <div className="notice error-notice">
      暂时无法确认任务状态。{readError && ` ${readError}`}
      <button className="secondary-button" disabled={refreshing} onClick={() => void refresh()}>
        {refreshing ? '读取中…' : '重新读取'}
      </button>
    </div>}
    {node.status === 'queued' || node.status === 'working' ? <div className="generation-progress">
      <span className="progress-orbit">✳</span><div><span className="eyebrow">{stale ? 'STATUS NOT CONFIRMED' : 'CLASSROOM IN SESSION'}</span><h3>{stale ? `上次记录：${progressTitle}` : progressTitle}</h3>
        <p>资料搜集 <i className={node.stage === 'sources' ? 'step-active' : 'step-done'}>●</i>　知识点 <i className={node.stage === 'knowledge' ? 'step-active' : node.stage === 'slides' ? 'step-done' : ''}>●</i>　课件 <i className={node.stage === 'slides' ? 'step-active' : ''}>●</i></p></div>
      {!stale && <span className="progress-pulse"><i /><i /><i /></span>}</div> : null}
    {error && <div className="notice error-notice">{error}</div>}
    {node.status === 'error' && node.error && <div className="node-error-panel"><span>!</span><div><b>这一节还没准备好</b><p>{node.error}</p>
      <button disabled={busy} onClick={() => void generate(false)}>{node.stage === 'sources' ? '重新搜集资料重试 →' : '沿用现有资料重试 →'}</button>
      {!node.source_capacity_full && <>
        <button className="secondary-button" disabled={busy} onClick={() => void generate(false, true)}>保留现有资料，补充搜集后重新生成</button>
        <details key={id} className="node-source-link">
          <summary>指定官方文档直链（可选）</summary>
          <p>仅接受系统支持的官方文档 HTTPS 直链，不能带查询参数或锚点。</p>
          <form className="node-source-form" onSubmit={event => {
            event.preventDefault()
            if (busy) return
            const sourceUrl = String(new FormData(event.currentTarget).get('source_url') ?? '').trim()
            if (!sourceUrl) return
            void generate(false, true, sourceUrl)
          }}>
            <label>官方文档 HTTPS 直链
              <input name="source_url" type="url" pattern="https://[^?#]+" title="请输入 HTTPS 直链，且不要包含查询参数或锚点" placeholder="https://…" required disabled={busy} />
            </label>
            <button className="node-source-submit" type="submit" disabled={busy}>按此网址补充并重试</button>
          </form>
        </details>
      </>}
    </div></div>}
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
