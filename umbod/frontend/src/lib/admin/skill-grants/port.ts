import type { GroupSkills, SkillGrantChange } from './domain/schemas.js';

export type GroupSkillCatalogue = GroupSkills & { groupInstance: string | null };
export type SkillGrantResult = 'applied' | 'group_instance_changed' | 'publication_not_current';

export interface GroupSkillGrants {
  listForGroup(groupId: string, signal: AbortSignal): Promise<GroupSkillCatalogue>;
  change(groupId: string, groupInstance: string, change: SkillGrantChange, signal: AbortSignal): Promise<SkillGrantResult>;
}
