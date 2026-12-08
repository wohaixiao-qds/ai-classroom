/** 书页(P7 两层导航新增):一本书的目录——篇(part)→大纲课,挂接课件平铺真实标题。
 *  课程库是书架(封面卡),点书进 /books/:topic,点课件行去阅读——解决「目录行名≠课件标题,
 *  挂接课折叠在手风琴里找不到」的问题:这一层全部平铺,名字用课件真名。
 *  T3 书末综合复测:全书读完 → 顶部横幅邀请 3~5 题抽样复测(薄弱优先,走 /grade 链)。 */
import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  BookOpen,
  ArrowRight,
  ArrowUpRight,
  Check,
  ChevronRight,
  Circle,
  CircleCheck,
  FileText,
  GraduationCap,
  Layers,
  Link as LinkIcon,
  LoaderCircle,
  Play,
  Route,
  ListTree,
  Plus,
} from "lucide-react";

import { PageError, PageLoading } from "../../components/PageState";
import { Button } from "../../components/ui/button";
import { Badge } from "../../components/ui/badge";
import { cn } from "../../lib/utils";
import { fetchAllCourses } from "../../lib/learningPath";
import { CheckpointOverlay } from "../reader";
import type { components } from "../../types/api.gen";
import { BookCover } from "./BookCover";
import "./library.css";

type OutlineCourse = components["schemas"]["OutlineCourse"];
type OutlineDetail = components["schemas"]["OutlineDetail"];
type CumulativePaper = components["schemas"]["CumulativePaper"];
type CumulativeItem = components["schemas"]["CumulativeItem"];

export function BookPage() {
  const { topic = "" } = useParams();
  const [detail, setDetail] = useState<OutlineDetail | null>(null);
  const [readyById, setReadyById] = useState<Map<string, boolean>>(new Map());
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  // T3 书末综合复测:全书读完才拉组卷;横幅可「稍后」收起,面板逐题复用复述卡
  const [paper, setPaper] = useState<CumulativePaper | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const [panelOpen, setPanelOpen] = useState(false);
  const [activeIdx, setActiveIdx] = useState<number | null>(null);
  const [passedIds, setPassedIds] = useState<Set<string>>(new Set());

  const load = useCallback(async () => {
    try {
      const [d, r] = await Promise.all([
        fetch(`/api/v1/outlines/${encodeURIComponent(topic)}`).then((res) => {
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          return res.json() as Promise<OutlineDetail>;
        }),
        fetchAllCourses().then(({ readyById }) => readyById),
      ]);
      setDetail(d);
      setReadyById(r);
    } catch (e: unknown) {
      setError(String(e));
    }
  }, [topic]);

  useEffect(() => {
    setDetail(null);
    setError(null);
    // T3 复测相关状态一并重置(换书不留上一本的横幅/面板/作答进度)
    setPaper(null);
    setPanelOpen(false);
    setActiveIdx(null);
    setPassedIds(new Set());
    setDismissed(false);
    void load();
  }, [load]);

  // 任一门在排队/备课中 → 8s 轮询,状态自动跟走(同旧 OutlineToc)
  const cooking = detail?.courses.some(
    (c) => c.prep_status === "queued" || c.prep_status === "running",
  );
  useEffect(() => {
    if (!cooking) return;
    const t = window.setInterval(() => void load(), 8000);
    return () => window.clearInterval(t);
  }, [cooking, load]);

  // T3:全书读完(与下方 rowComplete 同语义)才拉综合复测组卷;没读完/拉失败 → 无横幅
  const bookFinished =
    detail !== null &&
    detail.courses.length > 0 &&
    detail.courses.every(
      (c) =>
        (c.course_file_ids ?? []).length > 0 &&
        (c.course_file_ids ?? []).every((r) => readyById.get(r)),
    );
  const loadPaper = useCallback(async (): Promise<CumulativePaper | null> => {
    try {
      const r = await fetch(`/api/v1/books/${encodeURIComponent(topic)}/cumulative`);
      return r.ok ? ((await r.json()) as CumulativePaper) : null;
    } catch {
      return null;
    }
  }, [topic]);
  useEffect(() => {
    if (!bookFinished) return; // 没读完不拉卷(渲染处也按 bookFinished 短路,无横幅)
    let alive = true;
    void loadPaper().then((p) => {
      if (alive) setPaper(p);
    });
    return () => {
      alive = false;
    };
  }, [bookFinished, loadPaper]);

  const prep = async (title: string) => {
    setMsg("");
    const r = await fetch(`/api/v1/outlines/${encodeURIComponent(topic)}/prep`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!r.ok) {
      const d = (await r.json().catch(() => ({}))) as { detail?: string };
      setMsg(d.detail ?? `HTTP ${r.status}`);
      return;
    }
    setMsg(`「${title}」已经开始准备，完成后会出现在目录里。`);
    await load();
  };

  // T3 复测面板:开场重置本轮作答,从第 1 题开始;逐题过复述卡(CheckpointOverlay
  // 自带 /grade 提交与批改展示),全过或中途收起后回小结
  const openPanel = () => {
    setPassedIds(new Set());
    setPanelOpen(true);
    setActiveIdx(paper && paper.items.length > 0 ? 0 : null);
  };
  const handleItemPass = (item: CumulativeItem) => {
    setPassedIds((prev) => new Set(prev).add(item.page_id));
    if (paper && activeIdx !== null && activeIdx + 1 < paper.items.length) {
      setActiveIdx(activeIdx + 1);
    } else {
      setActiveIdx(null); // 最后一题过 → 留在小结;服务端状态在收起面板时再刷新(防列表中途换卷)
    }
  };
  const closePanel = () => {
    setPanelOpen(false);
    setActiveIdx(null);
    void loadPaper().then((p) => {
      if (p) setPaper(p); // 收起后刷新横幅状态(全部重测过会翻 completed)
    });
  };

  if (error) return <PageError message={`书目录加载失败:${error}`} />;
  if (!detail) return <PageLoading />;

  // 行级语义(2026-11-17 拍板 A·行内推进):多挂行=互补型,全片读完才算✓;
  // 游标在行内逐片推进(第一门含未读片的行→行内第一个未读附件),读完自动前进,
  // 不再「读任一片整行✓跳行」——那会把互补的兄弟片孤儿化(实测踩过:05 行读 state
  // 侧信道后整行✓,自我学习闭环无人推荐)
  const rowComplete = (c: OutlineCourse) =>
    (c.course_file_ids ?? []).length > 0 &&
    (c.course_file_ids ?? []).every((r) => readyById.get(r));
  const rowReadCount = (c: OutlineCourse) =>
    (c.course_file_ids ?? []).filter((r) => readyById.get(r)).length;
  // 游标行:第一门已出而未全读完;游标文件:该行第一个未读附件
  const cursor = detail.courses.find(
    (c) => (c.course_file_ids ?? []).length > 0 && !rowComplete(c),
  );
  const cursorFile = cursor?.course_file_ids?.find((r) => !readyById.get(r)) ?? null;
  const doneCount = detail.courses.filter(rowComplete).length;
  const nextToPrepare = detail.courses.find(
    (c) =>
      (c.course_file_ids ?? []).length === 0 &&
      c.prep_status !== "queued" &&
      c.prep_status !== "running",
  );
  // T3 当前作答的题(越界/未开答 → null;CheckpointOverlay 全屏弹层在面板之后渲染)
  const activeItem = activeIdx !== null && paper ? paper.items[activeIdx] : null;

  // 按篇分组(保序);无 part 归「正文」
  const groups: { part: string; items: { c: OutlineCourse; i: number }[] }[] = [];
  detail.courses.forEach((c, i) => {
    const part = c.part?.trim() || "正文";
    const last = groups[groups.length - 1];
    if (last && last.part === part) last.items.push({ c, i });
    else groups.push({ part, items: [{ c, i }] });
  });

  const preparedCount = detail.courses.filter((c) => (c.course_file_ids ?? []).length > 0).length;
  const percent = detail.courses.length ? Math.round((100 * doneCount) / detail.courses.length) : 0;

  return (
    <div className="workspace-page library-page book-page">
      <nav className="library-breadcrumb" aria-label="当前位置"><Link to="/courses" viewTransition>学习</Link><ChevronRight size={13} aria-hidden="true" /><span aria-current="page">{detail.topic}</span></nav>
      <header className="workspace-header library-page-header"><div className="workspace-heading"><h1 className="workspace-title">{detail.topic}</h1><p className="workspace-description">{detail.domain ? `${detail.domain} · ` : ""}按顺序整理好的学习内容。你可以接着上次的进度学，也可以从目录里挑一节。</p></div></header>

      <section className="library-surface book-overview" aria-label="课程概览">
        <div className="book-overview__intro"><BookCover title={detail.topic} domain={detail.domain ?? undefined} parts={groups.length} lessons={detail.courses.length} compact /><div><Badge variant={bookFinished ? "success" : cooking ? "warning" : doneCount > 0 ? "success" : "secondary"}>{bookFinished ? "已学完" : cooking ? "正在准备课程" : doneCount > 0 ? "学习中" : "还没开始"}</Badge><h2>{bookFinished ? "这本书学完了" : cursor ? `接着学：${cursor.title}` : nextToPrepare ? preparedCount > 0 ? "准备下一节课" : "从第一节开始" : cooking ? "课程正在准备中" : "从课程目录开始"}</h2><p>{bookFinished ? "可以打开目录回顾课程，或做一次综合复习。" : cursor ? cursor.goal ? `这一节会带你：${cursor.goal}` : "从上次停下的地方继续，边读边完成检查。" : nextToPrepare ? `先准备「${nextToPrepare.title}」，内容就绪后就可以开始学习。` : cooking ? "准备好的课程会自动出现在目录里。" : "打开目录，挑一节你感兴趣的内容开始。"}</p><div className="book-overview__facts"><span><Layers size={16} aria-hidden="true" />{groups.length} 篇</span><span><BookOpen size={16} aria-hidden="true" />{detail.courses.length} 节课</span><span><FileText size={16} aria-hidden="true" />已准备 {preparedCount} 节</span></div><div className="book-overview__actions">{cursorFile ? <Button asChild><Link to={`/read/${cursorFile}`} viewTransition>继续学习<ArrowRight size={16} aria-hidden="true" /></Link></Button> : nextToPrepare ? <Button onClick={() => void prep(nextToPrepare.title)}>准备这节课<ArrowRight size={16} aria-hidden="true" /></Button> : null}<Button variant="outline" asChild><a href="#book-toc-title">浏览课程目录<ListTree size={16} aria-hidden="true" /></a></Button></div></div></div>
        <div className="book-overview__progress"><p>学习进度</p><strong>{doneCount}<small> / {detail.courses.length} 节</small></strong><div className="library-part-progress" aria-label={`已完成 ${doneCount} / ${detail.courses.length} 节课`}>{groups.map((group, index) => <span key={`${group.part}-${index}`} title={`${group.part} · 完成 ${group.items.filter(({ c }) => rowComplete(c)).length}/${group.items.length} 节`}><i style={{ width: `${group.items.length ? (100 * group.items.filter(({ c }) => rowComplete(c)).length) / group.items.length : 0}%` }} /></span>)}</div><div><span>已完成 {doneCount} 节</span><span>{percent}%</span></div></div>
      </section>

      {msg && <p role="status" className="library-notice">{msg}</p>}
      {bookFinished && paper && !dismissed && paper.status !== "not_ready" && paper.items.length > 0 && <section className="library-notice book-cumulative-invite"><GraduationCap size={21} aria-hidden="true" /><div><h2>{paper.status === "completed" ? "全书复习完成" : "这本书学完了，来回顾一下吧"}</h2><p>{paper.status === "completed" ? `你已经复习了全部 ${paper.total_checkpoints} 个知识点，想巩固的话可以再练一次。` : `这次会挑出 ${paper.items.length} 道题，先复习薄弱内容，再看看其他课程。你的作答会记下来，方便之后复习。`}</p></div><div className="library-actions"><Button variant={paper.status === "completed" ? "outline" : "default"} onClick={openPanel}>{paper.status === "completed" ? "再复习一次" : "开始全书复习"}</Button>{paper.status !== "completed" && <Button variant="ghost" onClick={() => setDismissed(true)}>稍后</Button>}</div></section>}

      {panelOpen && paper && <section className="library-surface book-cumulative"><div className="library-section-heading"><h2>全书复习 · {paper.topic}</h2><span>已完成 {passedIds.size} / {paper.items.length} 题</span></div><ul>{paper.items.map((item, index) => <li key={`${item.course_id}:${item.page_id}`}>{passedIds.has(item.page_id) ? <CircleCheck size={18} className="text-success" aria-hidden="true" /> : <Circle size={18} className="text-muted-foreground" aria-hidden="true" />}<span className="book-cumulative__number">{index + 1}</span><div><strong>{item.question}</strong><span>{item.course_title}</span></div><Link to={`/read/${item.course_id}?section=${item.section_no}`} viewTransition>查看课程<ArrowUpRight size={15} aria-hidden="true" /></Link></li>)}</ul><footer><p>{passedIds.size === paper.items.length ? "这次复习完成，作答结果已经保存。" : "用自己的话说出理解，达到 70 分就算通过。卡住时可以先回到课程里看看。"}</p><div className="library-actions">{passedIds.size < paper.items.length && activeIdx === null && <Button onClick={() => { const next = paper.items.findIndex((item) => !passedIds.has(item.page_id)); if (next >= 0) setActiveIdx(next); }}>继续作答</Button>}<Button variant="ghost" onClick={closePanel}>收起</Button></div></footer></section>}
      {activeItem && <CheckpointOverlay key={`${activeItem.course_id}:${activeItem.page_id}`} question={activeItem.question} hint={activeItem.hint ?? null} courseId={activeItem.course_id} pageId={activeItem.page_id} onPass={() => handleItemPass(activeItem)} onClose={() => setActiveIdx(null)} />}

      <div className="book-layout"><section aria-labelledby="book-toc-title"><div className="library-section-heading"><h2 id="book-toc-title">课程目录</h2><span>选一节继续学习，或准备还没开始的课程</span></div>
        {groups.length > 0 ? <div className="library-surface book-toc">{groups.map((group, groupIndex) => <section className="book-part" key={`${group.part}-${groupIndex}`}><header><span className="book-part__number">{String(groupIndex + 1).padStart(2, "0")}</span><h3>{group.part}</h3><span>{group.items.length} 节课</span></header><ol>{group.items.map(({ c, i }) => {
          const refs = c.course_file_ids ?? [];
          const complete = rowComplete(c);
          const readCount = rowReadCount(c);
          const isCursor = c.id === cursor?.id;
          const busy = c.prep_status === "queued" || c.prep_status === "running";
          return <li key={c.id} className={cn("book-course", isCursor && "book-course--current")}>
            <div className="book-course__heading"><span className="book-course__number">{String(i + 1).padStart(2, "0")}</span><span className={cn("book-course__state", complete && "is-complete", isCursor && "is-current")}>{complete ? <Check size={16} aria-label="已学完" /> : busy ? <LoaderCircle size={16} className="animate-spin text-warning" aria-label="正在准备" /> : isCursor ? <Play size={14} aria-label="建议接着学习" /> : <Circle size={12} aria-hidden="true" />}</span><h4>{c.title}</h4><Badge variant={complete ? "success" : busy ? "warning" : isCursor ? "info" : "secondary"}>{complete ? "已学完" : busy ? c.prep_status === "running" ? "正在准备" : "即将开始" : isCursor ? "接下来" : refs.length ? "还没开始" : "待准备"}</Badge></div>
            <div className="book-course__body">{c.goal && <p className="book-course__goal"><span>本节会学到</span>{c.goal}</p>}{c.why && <p className="book-course__why"><span>学会之后</span>{c.why}</p>}
              {refs.length > 1 && <p className="book-course__pieces">本节有 {refs.length} 份学习材料，已完成 {readCount} 份；全部完成后，这节课就学完了。</p>}
              {refs.length > 0 && <ul className="book-files">{refs.map((fileId, index) => { const title = c.course_file_titles?.[index] || "学习材料"; const action = readyById.get(fileId) ? "回顾" : fileId === cursorFile ? "继续学习" : "开始学习"; return <li key={fileId}><FileText size={16} aria-hidden="true" /><Link to={`/read/${fileId}`} viewTransition className="book-file-name">{title}{refs.length > 1 && <small>材料 {index + 1} / {refs.length}</small>}</Link><span className={cn("book-file-state", readyById.get(fileId) && "is-complete")}>{readyById.get(fileId) ? <><CircleCheck size={15} aria-hidden="true" />已完成</> : fileId === cursorFile ? "下一步" : "未开始"}</span><Link className="book-file-open" to={`/read/${fileId}`} viewTransition aria-label={`${action}：《${title}》`}><span>{action}</span><ArrowRight size={16} aria-hidden="true" /></Link></li>; })}</ul>}
              {refs.length === 0 && !busy && <Button variant="outline" onClick={() => void prep(c.title)}><Plus size={15} aria-hidden="true" />生成课程内容</Button>}
              {busy && <div className="anim-progress book-course__activity" aria-label={c.prep_status === "running" ? "课程正在准备" : "课程即将开始准备"} />}
              {!!c.source_ids?.length && <div className="book-course__sources"><span>参考资料</span>{c.source_ids.map((id) => { const source = detail.source_evidence?.find((item) => item.id === id); return source ? <a key={id} href={source.url} target="_blank" rel="noreferrer" title={`查看原文：${source.title}`}>{source.title}<ArrowUpRight size={12} aria-hidden="true" /></a> : null; })}</div>}
            </div>
          </li>;
        })}</ol></section>)}</div> : <div className="library-empty"><ListTree size={27} aria-hidden="true" /><h3>目录暂时没有课程</h3><p>课程条目生成后会显示在这里。</p></div>}
      </section>

      <aside className="book-aside" aria-label="学习说明与参考资料">
        <section className="book-side-section"><h2><Route size={18} aria-hidden="true" />学习进度怎么计算</h2><ul><li>一节课可能有多份学习材料，全部完成后才算学完。</li><li>完成课程学习和检查后，这里的进度会更新。</li><li>全书学完后，可以做一次综合复习，看看哪些内容还需要巩固。</li></ul></section>
        <section className="book-side-section"><h2><LinkIcon size={18} aria-hidden="true" />本书参考资料</h2>{detail.source_status === "historical_unrecorded" ? <p>这本书创建得比较早，没有留下参考资料。</p> : detail.source_evidence?.length ? <><ul className="book-source-list">{detail.source_evidence.map((source) => <li key={source.id}><a href={source.url} target="_blank" rel="noreferrer" title={`打开原文：${source.title}`}>{source.title}<ArrowUpRight size={13} aria-hidden="true" /></a></li>)}</ul><p>想了解课程内容的来由，可以打开这些原文看看。</p></> : <p>这本书暂时没有可展示的参考资料。</p>}</section>
      </aside></div>
    </div>
  );
}
