import { z } from 'zod';
import { skillSourceIdSchema } from '../../skill-sources/domain/schemas.js';

const skillNameSchema = z.string().max(64).regex(/^[a-z0-9]+(-[a-z0-9]+)*$/);

export const groupSkillSchema = z.strictObject({
  source_id: skillSourceIdSchema,
  source_label: z.string().min(1),
  name: skillNameSchema,
  description: z.string().regex(/\S/),
  granted: z.boolean()
});

export const skillGrantPatchSchema = z.strictObject({
  operation: z.enum(['grant', 'revoke']),
  resource: z.strictObject({ kind: z.literal('skill'), source_id: skillSourceIdSchema, name: skillNameSchema }),
  action: z.literal('use')
});

export type GroupSkill = z.infer<typeof groupSkillSchema>;
type SkillGrantPatch = z.infer<typeof skillGrantPatchSchema>;
export type SkillGrantChange = { operation: SkillGrantPatch['operation']; sourceId: GroupSkill['source_id']; name: GroupSkill['name'] };
