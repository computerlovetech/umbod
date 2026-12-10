import type { GroupSkill } from '#lib/admin/skill-grants/domain/schemas.js';

export type SkillGrantSource = Readonly<{
  id: string;
  label: string;
  disambiguator: string;
  grantedCount: number;
  skills: readonly Readonly<GroupSkill>[];
}>;

type SourceSkills = { label: string; grantedCount: number; skills: GroupSkill[] };

export function skillGrantSources(items: readonly GroupSkill[]): readonly SkillGrantSource[] {
  const bySource = new Map<string, SourceSkills>();
  const labelCounts = new Map<string, number>();
  for (const skill of items) {
    const source = bySource.get(skill.source_id);
    if (source !== undefined) {
      source.skills.push({ ...skill });
      if (skill.granted) source.grantedCount += 1;
    } else {
      const label = skill.source_label.trim().replace(/\s+/gu, ' ');
      bySource.set(skill.source_id, { label, grantedCount: Number(skill.granted), skills: [{ ...skill }] });
      labelCounts.set(label, (labelCounts.get(label) ?? 0) + 1);
    }
  }
  return Array.from(bySource, ([id, source]) => ({
    id,
    ...source,
    disambiguator: (labelCounts.get(source.label) ?? 0) > 1 ? id : ''
  }));
}
