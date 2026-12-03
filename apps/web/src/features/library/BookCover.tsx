import { cn } from "../../lib/utils";

/** 书架与书目录共用的文册封面；同一书名保持固定色调。 */
export function BookCover({ title, domain, parts, lessons, compact = false }: {
  title: string;
  domain?: string;
  parts: number;
  lessons: number;
  compact?: boolean;
}) {
  let hash = 0;
  for (let i = 0; i < title.length; i++) hash = (hash * 31 + title.charCodeAt(i)) >>> 0;
  return (
    <div className={cn("library-cover", `library-cover--${hash % 3}`, compact && "library-cover--compact")} aria-hidden="true">
      <span className="library-cover__domain">{domain || "课程文册"}</span>
      <strong>{title}</strong>
      <span className="library-cover__motif"><i /><i /><i /><i /><b /></span>
      <span className="library-cover__count">{parts} 篇 · {lessons} 课</span>
    </div>
  );
}
