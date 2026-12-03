import type { LucideIcon } from "lucide-react";
import { LoaderCircle } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "../lib/utils";
import { Button } from "./ui/button";

/** 页面级加载态(骨架占位,避免布局跳动) */
export function PageLoading({ label = "加载中…" }: { label?: string }) {
  return (
    <div className="flex h-full items-center justify-center gap-2 text-sm text-muted-foreground">
      <LoaderCircle size={15} className="animate-spin" />
      {label}
    </div>
  );
}

/** 页面级错误态(可带重试) */
export function PageError({
  message,
  onRetry,
  back,
}: {
  message: string;
  onRetry?: () => void;
  back?: ReactNode;
}) {
  return (
    <div className="flex min-h-48 flex-col items-center justify-center gap-3 px-5 py-10 text-center" role="alert">
      <p className="max-w-lg break-words text-sm leading-relaxed text-destructive">{message}</p>
      {onRetry && (
        <Button variant="secondary" size="sm" onClick={onRetry}>
          重试
        </Button>
      )}
      {back}
    </div>
  );
}

/** 空态:图标 + 一句话说明 + 可选动作区 */
export function EmptyState({
  icon: Icon,
  title,
  hint,
  children,
  className,
}: {
  icon: LucideIcon;
  title: string;
  hint?: string;
  children?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-3 rounded-xl border border-border bg-card px-5 py-10 text-center",
        className,
      )}
    >
      <Icon size={24} className="text-primary" aria-hidden="true" />
      <p className="text-base font-medium">{title}</p>
      {hint && <p className="max-w-md text-sm leading-relaxed text-muted-foreground">{hint}</p>}
      {children}
    </div>
  );
}
