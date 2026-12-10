import { z } from 'zod';
import { skillSourceIdSchema } from '../../skill-sources/domain/schemas.js';

export const skillGrantGroupIdSchema = z.string().regex(/\P{White_Space}/u);

const skillNameSchema = z.string().max(64).regex(/^[a-z0-9]+(-[a-z0-9]+)*$/);

const groupSkillSchema = z.strictObject({
  source_id: skillSourceIdSchema,
  source_label: z.string().min(1),
  name: skillNameSchema,
  description: z.string().regex(/\S/),
  granted: z.boolean()
});

export const groupSkillsSchema = z.strictObject({
  group_id: skillGrantGroupIdSchema,
  items: z.array(groupSkillSchema).refine(
    (items): boolean => new Set(items.map(({ source_id, name }) => `${source_id}:${name}`)).size === items.length
  )
});

export const skillGrantPatchSchema = z.strictObject({
  operation: z.enum(['grant', 'revoke']),
  resource: z.strictObject({ kind: z.literal('skill'), source_id: skillSourceIdSchema, name: skillNameSchema }),
  action: z.literal('use')
});

export const skillGrantConflictSchema = z.object({ detail: z.object({ code: z.enum(['group_instance_changed', 'publication_not_current']) }) });

export type GroupSkill = z.infer<typeof groupSkillSchema>;
export type GroupSkills = z.infer<typeof groupSkillsSchema>;
export type SkillGrantPatch = z.infer<typeof skillGrantPatchSchema>;
export type SkillGrantChange = { operation: SkillGrantPatch['operation']; sourceId: GroupSkill['source_id']; name: GroupSkill['name'] };
