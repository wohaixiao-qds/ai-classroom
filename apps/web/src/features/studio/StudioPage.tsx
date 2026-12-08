/** 学习计划工作台：说明需求、查看进度、审阅课程安排。 */
import { Sprout, SquarePen } from "lucide-react";
import { useCallback, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { CostStatusPanel } from "../../components/CostPanel";
import { PageError, PageLoading } from "../../components/PageState";
import { FocusRegion, FocusWorkspace } from "../../components/FocusWorkspace";
import { SectionHeader } from "../../components/SectionHeader";
import { Button } from "../../components/ui/button";
import { useCatalog } from "../../hooks/useCatalog";
import { GenerationTasks } from "./GenerationTasks";
import { NotePicker } from "./NotePicker";
import { OutlinePanel } from "./OutlinePanel";
import type { StudioJobFocus } from "./studioRequest";
import { WishlistPanel } from "./WishlistPanel";
import { OutlineIntentChat } from "./OutlineIntentChat";
import { HarnessTasks } from "./HarnessTasks";
import "./studio.css";

export function StudioPage() {
  const { cat, err } = useCatalog();
  const [notePickerOpen, setNotePickerOpen] = useState(false);
  const [focusJob, setFocusJob] = useState<StudioJobFocus | null>(null);
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const outlineTaskId = searchParams.get("task");
  const setOutlineTaskId = useCallback((taskId: string, restored = false) => {
    // Restoring a chat must not override an explicitly linked course task.
    if (restored && new URLSearchParams(window.location.search).has("task")) return;
    void navigate(`/studio?task=${encodeURIComponent(taskId)}#harness-tasks`, { replace: restored });
  }, [navigate]);
  const noteTrigger = useRef<HTMLButtonElement>(null);

  if (err && !cat) return <PageError message={`加载失败:${err}`} />;
  if (!cat) return <PageLoading />;

  return (
    <FocusWorkspace className="workspace-page studio-page space-y-6" overviewLabel="返回学习计划">
      <header className="workspace-header">
        <div className="workspace-heading">
          <h1 className="workspace-title">学习计划</h1>
          <p className="workspace-description">先说想学什么，再查看学习计划和准备进度。课程安排准备好后，由你审阅决定。</p>
        </div>
      </header>

      <CostStatusPanel />

      <HarnessTasks focusTaskId={outlineTaskId} intentPanel={<FocusRegion id="intent" label="学习需求对话" summary="学习目标、完整对话与草稿"><section className="studio-intent-panel">
          <SectionHeader icon={Sprout} title="学习需求" hint="说说你想学什么、已有基础和希望解决的问题。发送消息只会整理需求，不会立刻开始生成。" />
          <OutlineIntentChat onTask={setOutlineTaskId} />
          {err && <p role="alert" className="mt-3 text-sm text-destructive">{err}</p>}
          <div className="studio-note-entry"><Button ref={noteTrigger} variant="ghost" className="min-h-11 text-muted-foreground" onClick={() => setNotePickerOpen(true)}><SquarePen size={16} aria-hidden="true" />从已有笔记生成</Button></div>
        </section></FocusRegion>} />

      <div className="studio-overview-history space-y-6">
      <GenerationTasks refreshKey="" focusJob={focusJob} />
      <details className="studio-secondary-panel"><summary className="min-h-11 cursor-pointer text-sm font-medium">历史领域大纲</summary><OutlinePanel /></details>
      <WishlistPanel refreshKey={0} onFocusJob={(job) => setFocusJob({ ...job })} />
      </div>
      {notePickerOpen && <NotePicker open onOpenChange={setNotePickerOpen} notes={cat.notes} returnFocus={() => noteTrigger.current?.focus()} onFocusJob={(job) => setFocusJob({ ...job })} />}
    </FocusWorkspace>
  );
}
