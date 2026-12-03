/** 生成中心：新建主题 → 生成任务 → 领域大纲 → 折叠待学清单。 */
import { Sprout, SquarePen } from "lucide-react";
import { useRef, useState } from "react";

import { PageError, PageLoading } from "../../components/PageState";
import { SectionHeader } from "../../components/SectionHeader";
import { Button } from "../../components/ui/button";
import { useCatalog } from "../../hooks/useCatalog";
import { GenerationTasks } from "./GenerationTasks";
import { NotePicker } from "./NotePicker";
import { OutlinePanel } from "./OutlinePanel";
import type { StudioJobFocus } from "./studioRequest";
import { WishlistPanel } from "./WishlistPanel";
import { OutlineIntentChat } from "./OutlineIntentChat";

export function StudioPage() {
  const { cat, err } = useCatalog();
  const [notePickerOpen, setNotePickerOpen] = useState(false);
  const [focusJob, setFocusJob] = useState<StudioJobFocus | null>(null);
  const [outlineTaskId, setOutlineTaskId] = useState<string | null>(null);
  const noteTrigger = useRef<HTMLButtonElement>(null);

  if (err && !cat) return <PageError message={`加载失败:${err}`} />;
  if (!cat) return <PageLoading />;

  return (
    <div className="workspace-page space-y-8">
      <header className="workspace-header">
        <div>
          <h1 className="workspace-title">生成中心</h1>
          <p className="workspace-description">聊清学习目标，跟随真实阶段进展，阅读为你规划的系统学习目录。</p>
        </div>
      </header>

      <section className="rounded-2xl border border-border bg-card p-4 shadow-(--shadow-1) sm:p-6">
        <SectionHeader icon={Sprout} title="学习需求对话" hint="先明确目标与范围，再规划大纲；已确认的需求和历史对话随时可回看。" />
        <OutlineIntentChat onTask={setOutlineTaskId} />
        {err && <p role="alert" className="mt-3 text-sm text-destructive">{err}</p>}
        <Button ref={noteTrigger} variant="ghost" className="mt-3 min-h-11 text-muted-foreground" onClick={() => setNotePickerOpen(true)}><SquarePen size={16} aria-hidden="true" />从已有笔记生成</Button>
      </section>

      <GenerationTasks refreshKey="" focusJob={focusJob} outlineTaskId={outlineTaskId} />
      <details className="rounded-2xl border border-border bg-card p-4 sm:p-6"><summary className="min-h-11 cursor-pointer text-sm font-medium">历史领域大纲</summary><OutlinePanel /></details>
      <WishlistPanel refreshKey={0} onFocusJob={(job) => setFocusJob({ ...job })} />
      {notePickerOpen && <NotePicker open onOpenChange={setNotePickerOpen} notes={cat.notes} returnFocus={() => noteTrigger.current?.focus()} onFocusJob={(job) => setFocusJob({ ...job })} />}
    </div>
  );
}
