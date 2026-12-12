import { useEffect, useState } from 'react'
import { Link, Route, Routes } from 'react-router-dom'
import type { CourseSummary } from './api/client'
import { api } from './api/client'
import { CourseListPage } from './features/course/CourseListPage'
import { CoursePage } from './features/course/CoursePage'
import { NodePage } from './features/node/NodePage'

export default function App() {
  const [mode, setMode] = useState<string>('loading')
  const [courses, setCourses] = useState<CourseSummary[]>([])
  useEffect(() => {
    api.health().then(value => setMode(value.mode)).catch(() => setMode('offline'))
    api.courses().then(setCourses).catch(() => setCourses([]))
  }, [])
  return <div className="app-shell">
    <header className="topbar">
      <Link className="brand" to="/">
        <span className="brand-mark"><span /><span /><span /></span>
        <span>知序 <i>CLASSROOM</i></span>
      </Link>
      <div className="topbar-right">
        <span className="local-tag"><span className="local-dot" /> 本地私有空间</span>
        {mode === 'fake' && <span className="demo-badge">演示模式（假模型）</span>}
        {mode === 'offline' && <span className="offline-badge">API 未连接</span>}
        <div className="avatar">Z</div>
      </div>
    </header>
    <div className="app-grid">
      <aside className="sidebar">
        <div className="side-heading">WORKSPACE <span>⌘ 1</span></div>
        <Link to="/" className="side-link active"><span>▦</span> 我的学习</Link>
        <div className="side-heading side-spaced">最近打开</div>
        <div className="recent-courses">
          {courses.slice(0, 5).map(course => <Link key={course.id} to={`/courses/${course.id}`} className="recent-link">
            <span className="recent-glyph">◈</span><span>{course.title}</span>
          </Link>)}
          {!courses.length && <p className="side-empty">开始创建你的第一门课</p>}
        </div>
        <div className="sidebar-bottom"><div className="sidebar-avatar">Z</div><div><b>本机学习者</b><small>所有内容保存在本机</small></div><span className="more-dots">···</span></div>
      </aside>
      <main className="main-content">
        <Routes>
          <Route path="/" element={<CourseListPage onCreated={() => api.courses().then(setCourses)} />} />
          <Route path="/courses/:courseId" element={<CoursePage />} />
          <Route path="/courses/:courseId/nodes/:nodeId" element={<NodePage />} />
          <Route path="*" element={<CourseListPage onCreated={() => api.courses().then(setCourses)} />} />
        </Routes>
      </main>
    </div>
  </div>
}
