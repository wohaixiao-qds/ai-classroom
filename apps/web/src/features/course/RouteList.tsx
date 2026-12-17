import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, apiErrorMessage, type Course } from '../../api/client'

const statusText: Record<string, string> = {
  empty: '待开始', queued: '排队中', working: '正在生成', ready: '已完成', error: '需要重试',
}
const stageText: Record<string, string> = {
  sources: '搜集资料', knowledge: '整理知识点', slides: '制作课件',
}
const phaseText: Record<string, string> = {
  sources: '正在搜集资料', writing: '正在编写知识初稿', review: '正在逐条语义复核',
  supplement: '正在补写', supplement_review: '正在逐条再复核', slides: '正在制作课件',
}
const basisNames: Record<string, string> = {
  topic: '学习主题', goal: '学习目标', depth: '目标深度', basis: '已有基础', scope_in: '想要包含', scope_out: '暂不包含',
  scope_cover: '范围覆盖', depth_nodes: '深度节点数', concept_first: '先概念后实践',
}

export function focusPositioning(field: string) {
  const target = document.getElementById(`positioning-${field}`) ?? document.getElementById('positioning-card')
  target?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  target?.focus({ preventScroll: true })
  if (target) {
    const previous = target.style.outline
    target.style.outline = '2px solid currentColor'
    window.setTimeout(() => { target.style.outline = previous }, 1600)
  }
}

export function RouteList({ course, onChange, stale = false }: {
  course: Course
  onChange: () => void
  stale?: boolean
}) {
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
    if (!pending || !window.confirm(`将生成 ${pending} 个节点，逐节排队。按断点搜集资料、编写初稿并语义复核；不足时最多补写两轮并再复核。搜索和模型调用次数随断点、审核结果及重试变化，可能需要数分钟。`)) return
    setBusy(true); setError('')
    try { await api.generateAll(course.id); onChange() }
    catch (cause) { setError(apiErrorMessage(cause, '排队失败')); onChange() }
    finally { setBusy(false) }
  }
  return <section className="route-section">
    <div className="route-topline"><div><span className="eyebrow">YOUR CURRICULUM · V{course.route_version}</span><h2>一条为你设计的学习路线</h2>
      <p>按顺序向前，每个节点都可以按你的节奏完成。你可以随时调整。</p></div>
      <button className="secondary-button" disabled={busy || !course.nodes.some(node => ['empty', 'error'].includes(node.status))} onClick={generateAll}>生成全部　↗</button></div>
    {course.route_notice && <div className="notice">◉ {course.route_notice}</div>}
    {course.assumptions.length > 0 && <div className="assumption-strip"><span className="micro-label">路线假设</span>{course.assumptions.map(item => <span className="assumption" key={item}>{item}</span>)}</div>}
    <p>路线依据：定位字段、编号参考和固定规则。教学编排是模型判断；参考线索不是事实证据。</p>
    {research.length > 0 && <div className="research-strip"><span>参考线索，不是证据</span>{research.map((item, index) => <a href={item.url} target="_blank" rel="noreferrer" key={item.url}>R{index + 1} · {item.title} ↗</a>)}</div>}
    <div className="route-list">
      {course.nodes.map((node, index) => {
        const progress = node.generation_progress
        const workingText = (progress && phaseText[progress.phase]
          ? `${phaseText[progress.phase]}${progress.round ? `（第 ${progress.round}/2 轮）` : ''}`
          : stageText[node.stage]) ?? '正在生成'
        const label = node.status === 'working' ? workingText : statusText[node.status]
        return <article className={`route-node node-${node.status}`} key={node.key}>
        <div className="node-timeline"><span>{String(index + 1).padStart(2, '0')}</span>{index < course.nodes.length - 1 && <i />}</div>
        <div className="route-node-body"><div className="route-node-header"><div className="route-kind">{node.kind === '实操' ? '⌘ 实践' : '◉ 概念'}</div>
          <span className={`node-status status-${node.status}`}>{node.status === 'working' && !stale && <i />} {stale && ['queued', 'working'].includes(node.status) ? `上次记录：${label}` : label}</span></div>
          <h3>{node.title}</h3><p>{node.goal}</p><small>{node.why}</small>
          <div className="node-keywords">{node.keywords.map(keyword => <span key={keyword}>{keyword}</span>)}</div>
          <div className="node-keywords">{node.basis?.length ? node.basis.map(token => {
            const [kind, value] = token.split(':')
            if (kind === 'draft') return <button type="button" key={token} onClick={() => focusPositioning(value)}>{basisNames[value] ?? value} ↥</button>
            if (kind === 'research') {
              const reference = research[Number(value.slice(1)) - 1]
              return reference ? <a key={token} href={reference.url} target="_blank" rel="noreferrer">{value} ↗</a> : <button key={token} disabled title="参考不存在">{value}</button>
            }
            return <span key={token} title={`固定规则：${basisNames[value] ?? value}`}>{basisNames[value] ?? value}</span>
          }) : <small>旧版路线，无依据</small>}</div>
          {node.error && <div className="node-error">{node.error}</div>}
          {node.content_stale && <div className="stale-banner">已有内容是按旧目标或深度生成的，请重新生成</div>}
          {node.status === 'ready' ? <Link className="node-action done-action" to={`/courses/${course.id}/nodes/${node.id}`}>进入本节 <span>↗</span></Link>
            : <>
              <button className="node-action" disabled={busy || ['queued', 'working'].includes(node.status)}
              onClick={async () => { setBusy(true); setError(''); try {
                if (node.status === 'error') await api.generate(node.id)
                else if (node.stage !== 'sources') await api.generate(node.id, true)
                else await api.generate(node.id)
                onChange()
              } catch (cause) { setError(apiErrorMessage(cause, '生成失败')); onChange() } finally { setBusy(false) } }}>
                {node.status === 'queued' || node.status === 'working' ? '生成中…' : node.status === 'error' ? node.stage === 'sources' ? '重新搜集资料重试' : '沿用现有资料重试' : node.stage !== 'sources' ? '重新生成' : '开始这一节'} <span>→</span></button>
              {node.status === 'error' && !node.source_capacity_full && <button className="secondary-button" disabled={busy}
                onClick={async () => {
                  setBusy(true); setError('')
                  try { await api.generate(node.id, false, true); onChange() }
                  catch (cause) { setError(apiErrorMessage(cause, '补充搜集资料失败')); onChange() }
                  finally { setBusy(false) }
                }}>保留已有内容，补充搜集资料</button>}
            </>}
        </div>
      </article>})}
    </div>
    <div className="revision-box"><span className="revision-symbol">↗</span><div className="revision-main"><span className="eyebrow">MAKE IT YOURS</span><h3>调整路线</h3>
      <p>只改目标或难度，请用上方定位聊天；这里会重排节点。</p><div className="revision-controls">
        <input value={revision} onChange={event => setRevision(event.target.value)} placeholder="例如：多加一节关于安全性的实践" disabled={busy} />
        <button disabled={busy || !revision.trim()} onClick={() => void revise()}>{busy ? '调整中…' : '调整路线 →'}</button>
      </div>{error && <div className="inline-error">{error}</div>}
    </div></div>
  </section>
}
