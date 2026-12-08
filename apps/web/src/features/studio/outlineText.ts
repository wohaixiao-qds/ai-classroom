const METADATA_LABELS: Record<string, string> = {
  audience_background: "已有基础",
  technical_versions: "技术版本",
  environment_conditions: "环境条件",
  source_fact: "来源事实",
  design_judgment: "教学设计判断",
  experience: "公开工程经验",
  known_gaps: "已知缺口",
};

const OUTLINE_FIELD_LABELS: Record<string, string> = {
  title: "标题", overview: "整体说明", reading_order: "课程顺序", version_conditions: "版本与条件",
  known_gaps: "尚未覆盖的内容", role: "课程类型", parent_id: "所属篇章", goal: "学习目标", why: "安排这门课的原因",
  requirement_ids: "关联的学习目标", scope: "学习范围", prerequisite_ids: "建议先学的课程", concepts: "概念安排",
  methods: "学习方法", experiences: "实践经验", source_ids: "参考资料", operations: "练习方式",
  pass_criteria: "掌握标准", depth: "学习深度", prerequisites: "开始前需要了解的内容", evidence_requirements: "检查时参考的内容",
  applicability: "适用情况",
};

export function outlineMetadataLabel(value: string): string {
  return METADATA_LABELS[value] ?? value;
}

export function outlineFieldLabel(value: string): string {
  return OUTLINE_FIELD_LABELS[value] ?? "其他内容";
}

/** Hide the workflow suffix from the page heading; the plan state is shown separately. */
export function outlineDisplayTitle(value: string): string {
  const title = value
    .replace(/\s*[：:]\s*系统课程大纲(?:\s*[（(]待审[）)])?\s*$/u, "")
    .replace(/\s*[（(]待审[）)]\s*$/u, "")
    .trim();
  return title || value;
}

/** Explain terms in short summaries; complete requirements and source excerpts retain their wording. */
export function outlineLearnerText(text: string): string {
  return outlineMetadataText(text)
    .replace(/ReAct 状态定义与输入输出接口/giu, "ReAct 如何读取当前情况、决定下一步并记录结果")
    .replace(/Thought\/Action\/Observation 的职责与逐步标注/giu, "学会区分 Thought（思考）、Action（采取行动）和 Observation（看到的结果），并把每一步记录下来")
    .replace(/agent\/软件系统基础与状态[—–-]动作[—–-]反馈概念/giu, "智能体、软件系统和“状态—行动—反馈”的基本概念")
    .replace(/编程语言基础/giu, "编程语言的基本概念")
    .replace(/设备与运行环境/giu, "学习所需的设备和运行环境")
    .replace(/具体产品或版本使用经验/giu, "相关产品或软件版本的使用经验")
    .trim();
}

export function outlinePrerequisiteItems(values: string[]): string[] {
  return values.flatMap((value) => outlineLearnerText(value)
    .replace(/^(?:如果|若)对这些基础(?:还)?不熟悉[，,]?\s*(?:可以)?先了解[：:]\s*/u, "")
    .split(/[、，,；]/u)
    .map((item) => item.trim())
    .filter(Boolean));
}

// Translate metadata names for reading; retain the saved artifact and its hashes.
export function outlineMetadataText(text: string): string {
  return text.replace(/(?<![\w-])(audience_background|technical_versions|environment_conditions|source_fact|design_judgment|experience|known_gaps)(?![\w-])/g,
    (key) => METADATA_LABELS[key]);
}
