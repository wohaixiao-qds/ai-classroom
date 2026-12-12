import type { Draft } from '../../api/client'

const fields: [keyof Draft, string][] = [
  ['topic', '学习主题'], ['goal', '学习目标'], ['depth', '目标深度'],
  ['basis', '已有基础'], ['scope_in', '想要包含'], ['scope_out', '暂不包含'],
]
const origins = { user: '你说', assistant: '建议', unknown: '待确认' }

export function DraftCard({ draft }: { draft: Draft }) {
  return <aside className="draft-card">
    <div className="draft-head"><div><span className="eyebrow">LEARNING BRIEF</span><h3>学习定位</h3></div><span className="draft-spark">✳</span></div>
    <p className="draft-intro">边聊边整理，随时可以在对话里修正。</p>
    <div className="draft-fields">
      {fields.map(([key, label]) => {
        const field = draft[key]
        const content = Array.isArray(field.value) ? field.value.join('、') : field.value
        return <div className={`draft-field ${content ? 'has-value' : ''}`} key={key}>
          <div className="draft-label"><span>{label}</span><small className={`origin origin-${field.origin}`}>{origins[field.origin]}</small></div>
          <p>{content || <i>还没有提到</i>}</p>
        </div>
      })}
    </div>
    <div className="draft-bottom"><span /> YOUR BRIEF · LIVE</div>
  </aside>
}
