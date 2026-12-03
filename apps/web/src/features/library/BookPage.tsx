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
    setMsg(`「${title}」已排队,正在备课…`);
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
      <header className="workspace-header library-page-header"><div><h1 className="workspace-title">{detail.topic}</h1><p className="workspace-description">{detail.domain ? `${detail.domain} · ` : ""}按篇和学习顺序展开，阅读每门课关联的真实课件。</p></div>{cursorFile && <Button asChild><Link to={`/read/${cursorFile}`} viewTransition>继续阅读<ArrowRight size={16} aria-hidden="true" /></Link></Button>}</header>

      <section className="library-surface book-overview" aria-label="书籍学习概览">
        <div className="book-overview__intro"><BookCover title={detail.topic} domain={detail.domain ?? undefined} parts={groups.length} lessons={detail.courses.length} compact /><div><Badge variant={bookFinished ? "success" : cooking ? "warning" : doneCount > 0 ? "success" : "secondary"}>{bookFinished ? "已学完" : cooking ? "备课中" : doneCount > 0 ? "学习中" : "待开始"}</Badge><h2>{bookFinished ? "全书课程已完成" : cursor ? `接下来：${cursor.title}` : "从目录开始学习"}</h2><p>{cursor?.goal || (preparedCount > 0 ? "已生成的课件可以直接阅读；尚未出课的内容，可在目录中点单备课。" : "目录已规划。选择想学的课程，点击点单备课后，课件会挂接到对应位置。")}</p><div className="book-overview__facts"><span><Layers size={16} aria-hidden="true" />{groups.length} 篇</span><span><BookOpen size={16} aria-hidden="true" />{detail.courses.length} 门大纲课</span><span><FileText size={16} aria-hidden="true" />已出 {preparedCount} 课</span></div></div></div>
        <div className="book-overview__progress"><p>全书学习进度</p><strong>{doneCount}<small> / {detail.courses.length}</small></strong><div className="library-part-progress" aria-label={`已学 ${doneCount} / ${detail.courses.length} 课`}>{groups.map((group, index) => <span key={`${group.part}-${index}`} title={`${group.part} · 已学 ${group.items.filter(({ c }) => rowComplete(c)).length}/${group.items.length}`}><i style={{ width: `${group.items.length ? (100 * group.items.filter(({ c }) => rowComplete(c)).length) / group.items.length : 0}%` }} /></span>)}</div><div><span>按大纲课计入完成</span><span>{percent}%</span></div></div>
      </section>

      {msg && <p role="status" className="library-notice">{msg}</p>}
      {bookFinished && paper && !dismissed && paper.status !== "not_ready" && paper.items.length > 0 && <section className="library-notice book-cumulative-invite"><GraduationCap size={21} aria-hidden="true" /><div><h2>{paper.status === "completed" ? "综合复测已完成" : "全书读完，检验一下掌握情况"}</h2><p>{paper.status === "completed" ? `全书 ${paper.total_checkpoints} 个检查点都重新确认过了，可以再测一轮。` : `抽 ${paper.items.length} 题，优先复习薄弱检查点并覆盖不同课程；批改结果照常进入复习排期。`}</p></div><div className="library-actions"><Button variant={paper.status === "completed" ? "outline" : "default"} onClick={openPanel}>{paper.status === "completed" ? "再测一轮" : "开始复测"}</Button>{paper.status !== "completed" && <Button variant="ghost" onClick={() => setDismissed(true)}>稍后</Button>}</div></section>}

      {panelOpen && paper && <section className="library-surface book-cumulative"><div className="library-section-heading"><h2>综合复测 · {paper.topic}</h2><span>本轮已过 {passedIds.size} / {paper.items.length}</span></div><ul>{paper.items.map((item, index) => <li key={`${item.course_id}:${item.page_id}`}>{passedIds.has(item.page_id) ? <CircleCheck size={18} className="text-success" aria-hidden="true" /> : <Circle size={18} className="text-muted-foreground" aria-hidden="true" />}<span className="book-cumulative__number">{index + 1}</span><div><strong>{item.question}</strong><span>{item.course_title}</span></div><Link to={`/read/${item.course_id}?section=${item.section_no}`} viewTransition>回读<ArrowUpRight size={15} aria-hidden="true" /></Link></li>)}</ul><footer><p>{passedIds.size === paper.items.length ? "本轮通过，批改结果已进入掌握度与间隔复习排期。" : "用自己的话逐题复述，70 分通过。卡住时可先回读对应课程。"}</p><div className="library-actions">{passedIds.size < paper.items.length && activeIdx === null && <Button onClick={() => { const next = paper.items.findIndex((item) => !passedIds.has(item.page_id)); if (next >= 0) setActiveIdx(next); }}>继续作答</Button>}<Button variant="ghost" onClick={closePanel}>收起</Button></div></footer></section>}
      {activeItem && <CheckpointOverlay question={activeItem.question} hint={activeItem.hint ?? null} courseId={activeItem.course_id} pageId={activeItem.page_id} onPass={() => handleItemPass(activeItem)} onClose={() => setActiveIdx(null)} />}

      <div className="book-layout"><section aria-labelledby="book-toc-title"><div className="library-section-heading"><h2 id="book-toc-title">课程目录</h2><span>按学习顺序 · 课件全部可见</span></div>
        {groups.length > 0 ? <div className="library-surface book-toc">{groups.map((group, groupIndex) => <section className="book-part" key={`${group.part}-${groupIndex}`}><header><span className="book-part__number">{String(groupIndex + 1).padStart(2, "0")}</span><h3>{group.part}</h3><span>{group.items.length} 课</span></header><ol>{group.items.map(({ c, i }) => {
          const refs = c.course_file_ids ?? [];
          const complete = rowComplete(c);
          const readCount = rowReadCount(c);
          const isCursor = c.id === cursor?.id;
          const busy = c.prep_status === "queued" || c.prep_status === "running";
          return <li key={c.id} className={cn("book-course", isCursor && "book-course--current")}>
            <div className="book-course__heading"><span className="book-course__number">{String(i + 1).padStart(2, "0")}</span><span className={cn("book-course__state", complete && "is-complete", isCursor && "is-current")}>{complete ? <Check size={16} aria-label="已学完" /> : busy ? <LoaderCircle size={16} className="animate-spin text-warning" aria-label="正在备课" /> : isCursor ? <Play size={14} aria-label="当前推荐课程" /> : <Circle size={12} aria-hidden="true" />}</span><h4>{c.title}</h4><Badge variant={complete ? "success" : busy ? "warning" : isCursor ? "info" : "secondary"}>{complete ? "已学完" : busy ? c.prep_status === "running" ? "备课中" : "排队中" : isCursor ? "接下来" : refs.length ? "未学习" : "待出课"}</Badge></div>
            <div className="book-course__body">{c.goal && <p className="book-course__goal">{c.goal}</p>}{c.why && <p className="book-course__why">学习动机：{c.why}</p>}
              {refs.length > 1 && <p className="book-course__pieces">{refs.length} 片互补课件 · 已学 {readCount} / {refs.length} 片<span>全部完成才计为本课学完</span></p>}
              {refs.length > 0 && <ul className="book-files">{refs.map((fileId, index) => <li key={fileId}><FileText size={16} aria-hidden="true" /><Link to={`/read/${fileId}`} viewTransition className="book-file-name">{c.course_file_titles?.[index] ?? fileId}{refs.length > 1 && <small>课件 {index + 1} / {refs.length}</small>}</Link><span className={cn("book-file-state", readyById.get(fileId) && "is-complete")}>{readyById.get(fileId) ? <><CircleCheck size={15} aria-hidden="true" />已学</> : fileId === cursorFile ? "从这读" : "已出课"}</span><Link className="book-file-open" to={`/read/${fileId}`} viewTransition aria-label={`阅读${c.course_file_titles?.[index] ?? fileId}`}><ArrowRight size={16} aria-hidden="true" /></Link></li>)}</ul>}
              {refs.length === 0 && !busy && <Button variant="outline" onClick={() => void prep(c.title)}><Plus size={15} aria-hidden="true" />点单备课</Button>}
              {busy && <div className="anim-progress book-course__activity" aria-label={c.prep_status === "running" ? "备课进行中" : "排队中"} />}
              {!!c.source_ids?.length && <div className="book-course__sources"><span>调研依据</span>{c.source_ids.map((id) => { const source = detail.source_evidence?.find((item) => item.id === id); return source ? <a key={id} href={source.url} target="_blank" rel="noreferrer" title={`抓取时间 ${source.fetched_at ?? "未知"} · 指纹 ${source.snapshot_sha256 ?? "未知"}`}>{source.title}<ArrowUpRight size={12} aria-hidden="true" /></a> : null; })}</div>}
            </div>
          </li>;
        })}</ol></section>)}</div> : <div className="library-empty"><ListTree size={27} aria-hidden="true" /><h3>目录暂时没有课程</h3><p>课程条目生成后会显示在这里。</p></div>}
      </section>

      <aside className="book-aside">
        {cursor && cursorFile ? <section className="library-surface book-next"><h2>下一步</h2><p className="book-next__position">第 {detail.courses.findIndex((c) => c.id === cursor.id) + 1} / {detail.courses.length} 课</p><h3>{cursor.title}</h3>{cursor.goal && <p>{cursor.goal}</p>}<Button asChild><Link to={`/read/${cursorFile}`} viewTransition>开始阅读<ArrowRight size={16} aria-hidden="true" /></Link></Button></section> : <section className="book-side-section"><h2><BookOpen size={18} aria-hidden="true" />{bookFinished ? "全书已学完" : "课件尚未开始"}</h2><p>{bookFinished ? "可以回读任意课程，也可以通过综合复测检查知识是否仍然清楚。" : "从目录中选择一门课，点击点单备课。已生成的课件会出现在课程下方。"}</p></section>}
        <section className="book-side-section"><h2><Route size={18} aria-hidden="true" />学习如何计入进度</h2><ul><li>每门大纲课可以关联一片或多片课件。</li><li>多片课件全部完成，整门课才标记为已学。</li><li>全书完成后可进行综合复测，优先覆盖薄弱检查点。</li></ul></section>
        <section className="book-side-section"><h2><LinkIcon size={18} aria-hidden="true" />调研来源</h2>{detail.source_status === "historical_unrecorded" ? <p>这本旧大纲没有保存调研来源记录。</p> : detail.source_evidence?.length ? <><ul className="book-source-list">{detail.source_evidence.map((source) => <li key={source.id}><a href={source.url} target="_blank" rel="noreferrer" title={`网页快照指纹 ${source.snapshot_sha256 ?? "未提供"}`}>{source.title}<ArrowUpRight size={13} aria-hidden="true" /></a></li>)}</ul><p>来源记录用于追溯课程设计依据，不代表先修关系或正文质量已经通过核验。</p></> : <p>尚未保存可展示的调研来源。</p>}</section>
      </aside></div>
    </div>
  );
}
