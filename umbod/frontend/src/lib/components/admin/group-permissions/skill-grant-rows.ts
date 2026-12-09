import type { GroupSkill } from '#lib/admin/skill-grants/domain/schemas.js';

export type SkillGrantRow = Readonly<GroupSkill & { showSourceId: boolean }>;

export function skillGrantRows(items: readonly GroupSkill[]): readonly SkillGrantRow[] {
  const sourceByLabel = new Map<string, string>();
  const ambiguousLabels = new Set<string>();
  for (const { source_id, source_label } of items) {
    const source = sourceByLabel.get(source_label);
    if (source !== undefined && source !== source_id) ambiguousLabels.add(source_label);
    sourceByLabel.set(source_label, source_id);
  }
  return items.map((item) => ({ ...item, showSourceId: ambiguousLabels.has(item.source_label) }));
}
