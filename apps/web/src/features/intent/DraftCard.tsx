import type { Draft } from '../../api/client'

export const fields: [keyof Draft, string][] = [
  ['topic', '学习主题'], ['goal', '学习目标'], ['depth', '目标深度'],
  ['basis', '已有基础'], ['scope_in', '想要包含'], ['scope_out', '暂不包含'],
]
const origins = { user: '用户原话', assistant: '助手建议', unknown: '未设置' }

export function DraftCard({ draft, positioning = false }: { draft: Draft; positioning?: boolean }) {
  return <aside className="draft-card">
    <div className="draft-head"><div><span className="eyebrow">LEARNING BRIEF</span><h3>学习定位</h3></div><span className="draft-spark">✳</span></div>
    <p className="draft-intro">边聊边整理，随时可以在对话里修正。</p>
    <div className="draft-fields">
      {fields.map(([key, label]) => {
        const field = draft[key]
        const content = Array.isArray(field.value) ? field.value.join('、') : field.value
        return <div id={positioning ? `positioning-${key}` : undefined} tabIndex={positioning ? -1 : undefined} className={`draft-field ${content ? 'has-value' : ''}`} key={key}>
          <div className="draft-label"><span>{label}</span><small className={`origin origin-${field.origin}`}>{origins[field.origin]}</small></div>
          <p>{content || <i>{key === 'depth' ? '未设置，按能上手生成' : '未设置'}</i>}</p>
          {field.origin === 'user' && content && <small>{field.quote ? `你的原话：${field.quote}` : '旧版定位，无原话依据'}</small>}
          {field.origin === 'assistant' && field.quote && <small>相关原话：{field.quote}</small>}
        </div>
      })}
    </div>
    <div className="draft-bottom"><span /> YOUR BRIEF · LIVE</div>
  </aside>
}
