import type { GroupSkills } from './domain/schemas.js';

export interface GroupSkillGrants {
  listForGroup(groupId: string, signal: AbortSignal): Promise<GroupSkills>;
}
