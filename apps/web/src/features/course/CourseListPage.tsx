import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type CourseSummary } from '../../api/client'

export function CourseListPage({ onCreated }: { onCreated: () => void }) {
  const [courses, setCourses] = useState<CourseSummary[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const navigate = useNavigate()
  const refresh = () => api.courses().then(setCourses).catch(() => setError('无法读取本地学习列表。请确认服务已经启动。'))
  useEffect(() => { refresh() }, [])
  const create = async () => {
    setBusy(true); setError('')
    try {
      const course = await api.newCourse()
      onCreated()
      navigate(`/courses/${course.id}`)
    } catch (cause) { setError(cause instanceof Error ? cause.message : '创建失败') }
    finally { setBusy(false) }
  }
  return <div className="home-page page-enter">
    <div className="breadcrumb"><span>工作空间</span><b>/</b><strong>我的学习</strong></div>
    <section className="welcome-panel">
      <div className="welcome-copy">
        <span className="eyebrow"><span className="spark">✳</span> YOUR PERSONAL LEARNING STUDIO</span>
        <h1>好奇心，<em>自有方向。</em></h1>
        <p>从一个想法开始。我们会帮你找到真正想学的内容，拆成一步步可以完成的学习路线。</p>
        <button className="primary-button start-button" onClick={create} disabled={busy}>
          <span>＋</span> {busy ? '正在准备…' : '开启一段新学习'} <b>→</b>
        </button>
      </div>
      <div className="orbit-art" aria-hidden="true">
        <div className="orbit orbit-one" /><div className="orbit orbit-two" /><div className="orbit orbit-three" />
        <div className="orbit-core">知<br /><small>序</small></div>
        <span className="orbit-star star-a">✳</span><span className="orbit-star star-b">✦</span>
        <span className="orbit-label orbit-label-a">LEARN / 01</span><span className="orbit-label orbit-label-b">GROW →</span>
      </div>
    </section>
    {error && <div className="notice error-notice" role="alert">{error}</div>}
    <section className="section-head">
      <div><span className="eyebrow">YOUR LIBRARY</span><h2>继续探索</h2></div>
      <span className="count-pill">{courses.length} 段学习</span>
    </section>
    {courses.length ? <div className="course-grid">
      {courses.map((course, index) => <Link to={`/courses/${course.id}`} className={`course-card card-tone-${index % 4}`} key={course.id}>
        <div className="course-card-top"><span className="course-icon">{['◈', '✳', '⌘', '✦'][index % 4]}</span><span className="course-arrow">↗</span></div>
        <div className="course-card-copy"><span className="eyebrow">LEARNING PATH · {String(course.id).padStart(2, '0')}</span>
          <h3>{course.title}</h3><p>{new Date(course.updated_at + 'Z').toLocaleDateString('zh-CN', { month: 'long', day: 'numeric' })} 最近更新</p>
        </div>
        <div className="course-progress"><span><i style={{ width: `${course.node_count ? course.ready_count / course.node_count * 100 : 0}%` }} /></span>
          <small>{course.ready_count}/{course.node_count} 节已完成</small></div>
      </Link>)}
    </div> : <div className="empty-library"><div className="empty-sigil">✳</div><div><h3>下一段学习，等你来定</h3><p>这里会收藏你的学习路线、笔记和课堂。</p></div><button className="quiet-button" onClick={create}>创建第一段学习 →</button></div>}
    <div className="home-foot"><span>BUILT FOR THE WAY YOU LEARN</span><span>LOCAL FIRST · PRIVATE BY DESIGN</span></div>
  </div>
}
