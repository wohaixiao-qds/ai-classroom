import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, apiErrorMessage, type Course } from '../../api/client'
import { IntentChat } from '../intent/IntentChat'
import { PositioningPanel } from '../intent/PositioningPanel'
import { RouteList } from './RouteList'

export function CoursePage() {
  const courseId = Number(useParams().courseId)
  const [course, setCourse] = useState<Course | null>(null)
  const [error, setError] = useState('')
  const [readError, setReadError] = useState('')
  const [stale, setStale] = useState(false)
  const [readFailures, setReadFailures] = useState(0)
  const [refreshing, setRefreshing] = useState(false)
  const [routeBusy, setRouteBusy] = useState(false)
  const refresh = useCallback(async () => {
    setRefreshing(true)
    try {
      const result = await api.course(courseId)
      setCourse(result)
      setReadError('')
      setStale(false)
      setReadFailures(0)
    } catch (cause) {
      setReadError(apiErrorMessage(cause, '读取学习失败'))
      setStale(true)
      setReadFailures(count => count + 1)
    } finally {
      setRefreshing(false)
    }
  }, [courseId])
  const createRoute = async () => {
    if (routeBusy) return
    setRouteBusy(true); setError('')
    try { await api.route(courseId); setError(''); await refresh() }
    catch (cause) { setError(apiErrorMessage(cause, '生成路线失败')); await refresh() }
    finally { setRouteBusy(false) }
  }
  useEffect(() => { refresh() }, [refresh])
  const generating = course?.nodes.some(node => ['queued', 'working'].includes(node.status)) ?? false
  useEffect(() => {
    if (refreshing || (!stale && course && !generating)) return
    if (stale && readFailures >= 5) return
    const delay = course && !stale ? 900 : Math.min(30_000, 1_000 * 2 ** Math.max(0, readFailures - 1))
    const timer = window.setTimeout(() => { void refresh() }, delay)
    return () => window.clearTimeout(timer)
  }, [course, generating, readFailures, refresh, refreshing, stale])
  if (!course) return <div className="loading-panel">
    <span>{readError || error || '正在打开你的学习…'}</span>
    {stale && <button className="secondary-button" disabled={refreshing} onClick={() => void refresh()}>
      {refreshing ? '读取中…' : '重新读取'}
    </button>}
  </div>
  return <div className="course-page page-enter">
    <div className="breadcrumb"><Link to="/">我的学习</Link><b>/</b><strong>{course.title}</strong></div>
    <div className="course-heading">
      <div><span className="eyebrow"><span className="live-dot" /> PERSONAL COURSE / {String(course.id).padStart(3, '0')}</span>
        <h1>{course.title}</h1><p>把好奇心整理成清晰、可实践的学习路线。</p></div>
      <div className="course-stat"><span className="stat-ring">{course.nodes.filter(node => node.status === 'ready').length}<small>/{course.nodes.length}</small></span>
        <span>节点完成</span></div>
    </div>
    {stale && <div className="notice error-notice">
      暂时无法确认节点状态。{readError && ` ${readError}`}
      <button className="secondary-button" disabled={refreshing} onClick={() => void refresh()}>
        {refreshing ? '读取中…' : '重新读取'}
      </button>
    </div>}
    {error && <div className="notice error-notice">{error}</div>}
    {!course.nodes.length ? <IntentChat course={course} onChange={refresh} onRoute={createRoute} routeBusy={routeBusy} /> : <><PositioningPanel course={course} onChange={refresh} /><RouteList course={course} onChange={refresh} stale={stale} /></>}
  </div>
}
