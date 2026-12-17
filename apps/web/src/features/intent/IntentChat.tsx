import { useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react'
import { api, type Course, type Message } from '../../api/client'
import { DraftCard } from './DraftCard'

export type IntentChatHandle = { send: (value: string) => Promise<void> }

export function IntentChat({ course, onChange, onRoute, routeBusy = false, positioning = false, onBusy, ref }: {
  course: Course; onChange: () => void; onRoute?: () => Promise<void>; routeBusy?: boolean
  positioning?: boolean; onBusy?: (busy: boolean) => void; ref?: Ref<IntentChatHandle>
}) {
  const [messages, setMessages] = useState<Message[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const tail = useRef<HTMLDivElement>(null)
  const history = () => api.messages(course.id).then(setMessages)
  useEffect(() => { history() }, [course.id])
  useEffect(() => { tail.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [messages, busy])
  const send = async (value: string) => {
    if (!value.trim() || busy) return
    setText(value); setBusy(true); onBusy?.(true); setError('')
    try { await api.chat(course.id, value); setText(''); await history(); onChange() }
    catch (cause) { setError(cause instanceof Error ? cause.message : '发送失败') }
    finally { setBusy(false); onBusy?.(false) }
  }
  useImperativeHandle(ref, () => ({ send }))
  return <div className="intent-layout" style={positioning ? { gridTemplateColumns: 'minmax(0, 1fr)' } : undefined}>
    <section className="conversation-panel">
      <div className="conversation-heading"><div><span className="eyebrow">DISCOVERY SESSION</span><h2>{positioning ? '继续调整定位 / 深度；这里不会重排路线' : '先从你的想法开始'}</h2></div>
        <span className="conversation-counter">{course.ask_count} <i>/ 5 个问题</i></span></div>
      <p className="conversation-sub">没有标准答案，想到什么就说什么。</p>
      <div className="message-list">
        {messages.map((message, index) => <div className={`chat-row ${message.role === 'user' ? 'from-user' : 'from-assistant'}`} key={message.id}>
          <span className={`message-avatar ${message.role === 'user' ? 'user-face' : ''}`}>{message.role === 'user' ? 'Z' : '✳'}</span>
          <div><span className="message-author">{message.role === 'user' ? '你' : '知序'}{index === 0 && message.role === 'assistant' && <i> • 引导老师</i>}</span>
            <div className="message-bubble">{message.content}</div></div>
        </div>)}
        {busy && <div className="typing-row"><span /><span /><span /> 正在整理你的想法…</div>}
        <div ref={tail} />
      </div>
      <div className="suggested-prompts"><span>可以从这里聊起</span>
        {['我最近想学……', '我的目标是……'].map(prompt => <button key={prompt} onClick={() => setText(prompt)}>{prompt} <span>↗</span></button>)}</div>
      {error && <div className="inline-error" role="alert">{error}</div>}
      <form className="chat-composer" onSubmit={event => { event.preventDefault(); void send(text) }}>
        <textarea value={text} onChange={event => setText(event.target.value)} placeholder="告诉我，你最近好奇什么？"
          disabled={busy} rows={2} onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); void send(text) } }} />
        <div className="composer-bottom"><span>↵ 发送 · ⇧↵ 换行</span><button className="send-button" disabled={busy || !text.trim()}>发送 <b>↑</b></button></div>
      </form>
    </section>
    {!positioning && <div className="draft-column"><DraftCard draft={course.draft} />
      {course.ready && <div className="ready-card"><span className="ready-check">✓</span><div><b>定位已经清晰</b><p>我们可以开始搭建你的学习路线了。</p></div>
        <button className="primary-button" disabled={busy || routeBusy} onClick={() => void onRoute?.()}>{routeBusy ? '正在生成路线…' : '确认定位，开始出路线 →'}</button>
      </div>}
      {!course.ready && Boolean(course.draft.topic.value) && <button className="skip-link" disabled={busy || routeBusy} onClick={() => void onRoute?.()}>{routeBusy ? '正在生成路线…' : '不问了，直接出路线 →'}</button>}
    </div>}
  </div>
}
