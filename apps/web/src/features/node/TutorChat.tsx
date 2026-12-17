import { useEffect, useRef, useState } from 'react'
import { api, type Message, type Node } from '../../api/client'
import { ask } from '../../api/sse'

type DisplayMessage = Message | { id: string; role: 'assistant'; content: string; links: Message['links']; error: string | null; created_at: string }

export function TutorChat({ node }: { node: Node }) {
  const [messages, setMessages] = useState<Message[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [partial, setPartial] = useState<DisplayMessage | null>(null)
  const [error, setError] = useState('')
  const tail = useRef<HTMLDivElement>(null)
  const aborter = useRef<AbortController | null>(null)
  const refresh = () => api.messages(node.course_id, node.id).then(setMessages)
  useEffect(() => { refresh() }, [node.id])
  useEffect(() => () => aborter.current?.abort(), [])
  useEffect(() => { tail.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [messages, partial])
  const send = async (question: string) => {
    if (!question.trim() || busy) return
    setBusy(true); setText(''); setError('')
    const controller = new AbortController()
    aborter.current = controller
    const current: DisplayMessage = { id: `pending-${Date.now()}`, role: 'assistant', content: '', links: [], error: null, created_at: new Date().toISOString() }
    setPartial(current)
    try {
      for await (const event of ask(node.id, question, controller.signal)) {
        if (event.type === 'delta') setPartial(old => old && ({ ...old, content: old.content + event.text }))
        if (event.type === 'links') setPartial(old => old && ({ ...old, links: event.links }))
        if (event.type === 'error') {
          setError(event.message)
          setPartial(old => old && ({ ...old, error: event.message }))
        }
        if (event.type === 'done') setPartial(null)
      }
      await refresh()
    } catch (cause) {
      if (controller.signal.aborted) return
      setError(cause instanceof Error ? cause.message : '答疑连接中断')
      await refresh().catch(() => undefined)
    } finally {
      if (aborter.current === controller) aborter.current = null
      setPartial(null); setBusy(false)
    }
  }
  const display: DisplayMessage[] = partial ? [...messages, partial] : messages
  const usable = node.knowledge ? [node.knowledge.concepts, node.knowledge.practices, node.knowledge.pitfalls, node.knowledge.experiences].flat().filter(item => item.valid === true) : []
  return <section className="tutor-view">
    <div className="tutor-heading"><div><span className="eyebrow">ASK YOUR TEACHER</span><h2>本节答疑</h2><p>可以问概念、实践，或任何课件之外的问题。</p></div>
      <span className="teacher-indicator"><i />课堂老师在线</span></div>
    <div className="tutor-context"><span>⌘</span><div><b>回答使用当前有效知识点和联网正文</b><p>每段显示 K 或联网编号依据；引用存在不代表语义已证实。没有可引用依据时会明确拒答。</p></div></div>
    <div className="tutor-messages">
      {!display.length && <div className="tutor-welcome"><span className="tutor-sigil">✳</span><h3>从一个问题开始</h3><p>把不清楚的地方说出来，我们一起拆解。</p>
        <div className="question-chips"><button onClick={() => setText('这节课最重要的概念是什么？')}>提炼关键概念</button><button onClick={() => setText('可以再给我一个更简单的实践例子吗？')}>再看一个例子</button></div></div>}
      {display.map(message => <article className={`tutor-message ${message.role === 'user' ? 'user-message' : 'assistant-message'}`} key={message.id}>
        {message.role === 'assistant' && <span className="tutor-avatar">✳</span>}
        <div><div className="tutor-author">{message.role === 'user' ? '你' : '知序 · 本节老师'}</div>
          <div className="tutor-bubble">{message.content || (busy && message === partial ? '正在查找并组织回答…' : '')}
            {message.error && <div className="incomplete-answer"><span>◷</span> 回答没有写完：{message.error}</div>}</div>
          {!!message.links.length && <div className="answer-sources"><span>联网参考</span>{message.links.map(link => <a key={link.n} href={link.url} target="_blank" rel="noopener noreferrer">[{link.n}] {link.title} ↗</a>)}</div>}
          {message.role === 'assistant' && /\[K\d+\]/.test(message.content) && <div className="answer-sources"><span>依据（当前知识点编号）</span>{[...new Set(message.content.match(/\[K\d+\]/g))].map(citation => {
            const entry = usable[Number(citation.slice(2, -1)) - 1]
            return <span key={citation}>{citation} {entry?.title || '当前依据已变化，请重新提问'}</span>
          })}</div>}
        </div>
      </article>)}
      {error && <div className="inline-error">{error}</div>}
      <div ref={tail} />
    </div>
    <form className="tutor-composer" onSubmit={event => { event.preventDefault(); void send(text) }}>
      <textarea value={text} onChange={event => setText(event.target.value)} disabled={busy}
        placeholder="输入你的问题…" rows={2} onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); void send(text) } }} />
      <div><span>{busy ? '老师正在整理回答…' : '回答会自动保存到本节'}</span><button disabled={busy || !text.trim()} aria-label="发送问题">{busy ? '…' : '↑'}</button></div>
    </form>
  </section>
}
