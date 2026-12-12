import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, type Course } from '../../api/client'
import { IntentChat } from '../intent/IntentChat'
import { RouteList } from './RouteList'

export function CoursePage() {
  const courseId = Number(useParams().courseId)
  const [course, setCourse] = useState<Course | null>(null)
  const [error, setError] = useState('')
  const [routeBusy, setRouteBusy] = useState(false)
  const refresh = useCallback(() => api.course(courseId).then(setCourse).catch(cause =>
    setError(cause instanceof Error ? cause.message : '读取学习失败')), [courseId])
  const createRoute = async () => {
    if (routeBusy) return
    setRouteBusy(true); setError('')
    try { await api.route(courseId); await refresh() }
    catch (cause) { setError(cause instanceof Error ? cause.message : '生成路线失败'); await refresh() }
    finally { setRouteBusy(false) }
  }
  useEffect(() => { refresh() }, [refresh])
  const generating = course?.nodes.some(node => ['queued', 'working'].includes(node.status)) ?? false
  useEffect(() => {
    if (!generating) return
    const timer = window.setInterval(refresh, 900)
    return () => window.clearInterval(timer)
  }, [generating, refresh])
  if (!course) return <div className="loading-panel">{error || '正在打开你的学习…'}</div>
  return <div className="course-page page-enter">
    <div className="breadcrumb"><Link to="/">我的学习</Link><b>/</b><strong>{course.title}</strong></div>
    <div className="course-heading">
      <div><span className="eyebrow"><span className="live-dot" /> PERSONAL COURSE / {String(course.id).padStart(3, '0')}</span>
        <h1>{course.title}</h1><p>把好奇心整理成清晰、可实践的学习路线。</p></div>
      <div className="course-stat"><span className="stat-ring">{course.nodes.filter(node => node.status === 'ready').length}<small>/{course.nodes.length}</small></span>
        <span>节点完成</span></div>
    </div>
    {error && <div className="notice error-notice">{error}</div>}
    {!course.nodes.length ? <IntentChat course={course} onChange={refresh} onRoute={createRoute} routeBusy={routeBusy} /> : <RouteList course={course} onChange={refresh} />}
  </div>
}
