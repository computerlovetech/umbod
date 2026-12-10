import { z } from 'zod';
import { groupInstanceHeaderSchema, HttpError, SchemaValidationError, type Transport } from '../infrastructure/transport.js';
import { skillGrantConflictSchema, groupSkillsSchema, skillGrantGroupIdSchema, skillGrantPatchSchema, type SkillGrantChange } from './domain/schemas.js';
import type { GroupSkillCatalogue, GroupSkillGrants, SkillGrantResult } from './port.js';

const groupInstanceHeader = 'Group-Instance';
const skillCatalogueResult = z.strictObject({
  body: groupSkillsSchema,
  headers: z.strictObject({ [groupInstanceHeader]: groupInstanceHeaderSchema.nullable().catch(null) })
}).transform(({ body, headers }): GroupSkillCatalogue => ({ ...body, groupInstance: headers[groupInstanceHeader] }));

function groupQuery(groupId: string): URLSearchParams {
  const group = skillGrantGroupIdSchema.safeParse(groupId);
  if (!group.success) throw new SchemaValidationError('outbound', group.error.issues);
  return new URLSearchParams({ group_id: group.data });
}

export class SkillGrantsRoute implements GroupSkillGrants {
  constructor(private readonly transport: Transport) {}

  async listForGroup(groupId: string, signal: AbortSignal): Promise<GroupSkillCatalogue> {
    return this.transport.request({
      method: 'GET', path: `/admin/permissions/skill-grants?${groupQuery(groupId)}`,
      responseBody: { kind: 'json-with-headers', headers: [groupInstanceHeader] }, outputSchema: skillCatalogueResult, signal
    });
  }

  async change(groupId: string, groupInstance: string, change: SkillGrantChange, signal: AbortSignal): Promise<SkillGrantResult> {
    const query = groupQuery(groupId);
    try {
      await this.transport.request<void>({
        method: 'PATCH', path: `/admin/permissions/group-grants?${query}`,
        body: { operation: change.operation, resource: { kind: 'skill', source_id: change.sourceId, name: change.name }, action: 'use' },
        inputSchema: skillGrantPatchSchema, conditionalHeaders: { [groupInstanceHeader]: groupInstance },
        expectedStatus: 204, redirect: 'error', signal
      });
      return 'applied';
    } catch (error) {
      if (error instanceof HttpError && error.status === 409) {
        const conflict = skillGrantConflictSchema.safeParse(error.body);
        if (conflict.success) return conflict.data.detail.code;
      }
      throw error;
    }
  }
}
