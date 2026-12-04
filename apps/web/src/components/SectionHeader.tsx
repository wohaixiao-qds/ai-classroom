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
    <div className={cn("mb-4 flex flex-wrap items-baseline gap-x-3 gap-y-1", className)}>
      <div className="inline-flex max-w-full items-center gap-2">
        <Icon size={18} className="shrink-0 text-muted-foreground" aria-hidden="true" />
        <h2 className="text-lg font-semibold leading-snug">{title}</h2>
        {count !== undefined && <span className="text-sm text-muted-foreground tabular-nums">{count}</span>}
      </div>
      {hint && <p className="min-w-0 text-sm leading-relaxed text-muted-foreground">{hint}</p>}
    </div>
  );
}
