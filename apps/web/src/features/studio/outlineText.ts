const METADATA_LABELS: Record<string, string> = {
  audience_background: "已有基础",
  technical_versions: "技术版本",
  environment_conditions: "环境条件",
  source_fact: "来源事实",
  design_judgment: "教学设计判断",
  experience: "公开工程经验",
  known_gaps: "已知缺口",
};

export function outlineMetadataLabel(value: string): string {
  return METADATA_LABELS[value] ?? value;
}

// Translate metadata names for reading; retain the saved artifact and its hashes.
export function outlineMetadataText(text: string): string {
  return text.replace(/(?<![\w-])(audience_background|technical_versions|environment_conditions|source_fact|design_judgment|experience|known_gaps)(?![\w-])/g,
    (key) => METADATA_LABELS[key]);
}
