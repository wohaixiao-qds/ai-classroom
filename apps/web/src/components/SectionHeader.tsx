import type { LucideIcon } from "lucide-react";

import { cn } from "../lib/utils";

/** 分区标题：清晰的标题、数量和说明，避免装饰线压过内容。 */
export function SectionHeader({
  icon: Icon,
  title,
  count,
  hint,
  className,
}: {
  icon: LucideIcon;
  title: string;
  count?: number;
  hint?: string;
  className?: string;
}) {
  return (
    <div className={cn("mb-4 flex flex-wrap items-center gap-x-3 gap-y-1", className)}>
      <Icon size={18} className="shrink-0 text-muted-foreground" aria-hidden="true" />
      <h2 className="text-lg font-semibold leading-snug">{title}</h2>
      {count !== undefined && <span className="ml-auto text-sm text-muted-foreground tabular-nums">{count}</span>}
      {hint && <p className="w-full text-sm leading-relaxed text-muted-foreground">{hint}</p>}
    </div>
  );
}
