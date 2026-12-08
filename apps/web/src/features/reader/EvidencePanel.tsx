import { FileCheck2 } from "lucide-react";
import type { CourseV2, EvidenceItem } from "../../types/csl";

const SUPPORT_LABEL: Record<EvidenceItem["support"], string> = {
  supported: "初步判断：原文有依据",
  partial: "初步判断：原文支持其中一部分",
  unsupported: "初步判断：暂未找到足够依据",
  uncertain: "目前还无法判断是否有依据",
  unreviewed: "尚未完成核对",
};

/** 把每节引用的摘录与原文放在一起，方便学习者核对出处和上下文。 */
export function EvidencePanel({ course }: { course: CourseV2 }) {
  const items = new Map((course.meta.evidence ?? []).map((e) => [e.id, e]));
  const sections = course.sections.map((section) => ({
    heading: section.heading,
    id: section.id,
    refs: [...new Set(section.blocks.flatMap((b) => b.evidence_ids ?? []))]
      .map((id) => items.get(id))
      .filter((e): e is EvidenceItem => e !== undefined),
  })).filter((section) => section.refs.length > 0);
  const review = course.meta.publication_review;
  const reviewStatus = review?.status === "program_passed"
    ? `系统检查已通过，AI 初步核对也已完成 · ${new Date(review.reviewed_at).toLocaleDateString("zh-CN")}（重要内容可打开原文确认）`
    : review?.status === "model_reviewed"
      ? `AI 已完成初步检查 · ${new Date(review.reviewed_at).toLocaleDateString("zh-CN")}`
      : review?.status === "blocked"
        ? "课件中有些内容还需要核对"
        : review?.status === "unreviewed"
          ? "这份课件还没有完成核对"
          : "这份课件还没有检查记录";

  return (
    <section className="reader-evidence" aria-label="课程参考原文">
      <h2><FileCheck2 size={21} aria-hidden="true" />这节课参考了哪些原文？</h2>
      <p className="reader-evidence-status">{reviewStatus}</p>
      <p className="reader-evidence-description">
        这里汇集了每节课引用的原文，帮助你看清课程内容从哪里来。点击正文中的“原文[编号]”，可直接查看对应摘录。
      </p>
      <p className="reader-evidence-description">
        AI 的判断仅供参考。遇到重要内容，可以打开来源网页看看前后文。
      </p>
      {sections.length === 0 ? (
        <p className="reader-evidence-empty">这节课暂时没有可展示的原文摘录。你可以继续阅读，也可以向老师提问。</p>
      ) : <div className="reader-evidence-sections">
        {sections.map((section) => (
          <details key={section.id} id={`evidence-${encodeURIComponent(section.id)}`}>
            <summary>{section.heading}<span>{section.refs.length} 段原文</span></summary>
            <ul>
              {section.refs.map((item) => {
                const source = course.meta.sources?.find((s, i) => (s.id ?? i + 1) === item.source_id);
                return (
                  <li key={item.id} data-source-id={item.source_id ?? undefined} className="min-w-0 text-sm">
                    <p className="reader-evidence-point">{item.point}</p>
                    {item.quote && (
                      <div className="reader-evidence-quote">
                        <p>原文摘录</p>
                        <blockquote>{item.quote}</blockquote>
                      </div>
                    )}
                    <div className="reader-evidence-meta">
                      {source && (
                        <a className="text-primary underline decoration-dotted [overflow-wrap:anywhere]"
                          href={source.url} target="_blank" rel="noopener noreferrer">
                          打开来源网页：{source.title}
                        </a>
                      )}
                      <span>{item.quote_status === "matched" ? "在原文中找到了这段摘录" : "还没能在已保存的原文中找到这段摘录"}</span>
                      <span>{SUPPORT_LABEL[item.support]}</span>
                    </div>
                    {item.reason && <details className="reader-evidence-description">
                      <summary>查看这项初步判断的说明</summary>
                      <p className="mt-2 whitespace-pre-wrap">{item.reason}</p>
                    </details>}
                  </li>
                );
              })}
            </ul>
          </details>
        ))}
      </div>}
    </section>
  );
}
