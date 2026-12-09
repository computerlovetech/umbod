import { SchemaValidationError, type Transport } from '../infrastructure/transport.js';
import { groupSkillsSchema, skillGrantGroupIdSchema, type GroupSkills } from './domain/schemas.js';
import type { GroupSkillGrants } from './port.js';

export class SkillGrantsRoute implements GroupSkillGrants {
  constructor(private readonly transport: Transport) {}

  listForGroup(groupId: string, signal: AbortSignal): Promise<GroupSkills> {
    const group = skillGrantGroupIdSchema.safeParse(groupId);
    if (!group.success) return Promise.reject(new SchemaValidationError('outbound', group.error.issues));
    const query = new URLSearchParams({ group_id: group.data });
    return this.transport.request({
      method: 'GET', path: `/admin/permissions/skill-grants?${query}`, outputSchema: groupSkillsSchema, signal
    });
  }
}
