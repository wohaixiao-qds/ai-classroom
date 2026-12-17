import { useRef, useState } from 'react'
import type { Course } from '../../api/client'
import { DraftCard } from './DraftCard'
import { IntentChat, type IntentChatHandle } from './IntentChat'

const depths = ['了解', '能上手', '能独立做项目', '精通'] as const

export function PositioningPanel({ course, onChange }: { course: Course; onChange: () => void }) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const chat = useRef<IntentChatHandle>(null)
  return <section id="positioning-card" tabIndex={-1} aria-label="学习定位与深度">
    <h2>学习定位与深度 <small>{String(course.draft.depth.value || '能上手（默认）')}</small></h2>
    <DraftCard draft={course.draft} positioning />
    <div role="group" aria-label="修改学习深度" style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
      {depths.map(depth => <button type="button" key={depth} disabled={busy}
        className={(course.draft.depth.value || '能上手') === depth ? 'primary-button' : 'secondary-button'}
        aria-pressed={course.draft.depth.value === depth}
        onClick={() => {
          setOpen(true)
          void chat.current?.send(`把学习深度改为「${depth}」，其他定位保持不变。`)
        }}>{depth}</button>)}
    </div>
    <p>修改深度会把已有产出标为过期；需要重新生成。路线节点数不会自动调整，可在下方调整路线。</p>
    <button type="button" className="secondary-button" onClick={() => setOpen(value => !value)}>{open ? '收起定位聊天' : '继续聊定位 / 深度'}</button>
    <div hidden={!open}><IntentChat course={course} onChange={onChange} positioning onBusy={setBusy} ref={chat} /></div>
  </section>
}
