import { z } from 'zod';
import { skillSourceIdSchema } from '../../skill-sources/domain/schemas.js';

export const skillGrantGroupIdSchema = z.string().regex(/\P{White_Space}/u);

const groupSkillSchema = z.strictObject({
  source_id: skillSourceIdSchema,
  source_label: z.string().min(1),
  name: z.string().max(64).regex(/^[a-z0-9]+(-[a-z0-9]+)*$/),
  description: z.string().regex(/\S/),
  granted: z.boolean()
});

export const groupSkillsSchema = z.strictObject({
  group_id: skillGrantGroupIdSchema,
  items: z.array(groupSkillSchema).refine(
    (items): boolean => new Set(items.map(({ source_id, name }) => `${source_id}:${name}`)).size === items.length
  )
});

export type GroupSkill = z.infer<typeof groupSkillSchema>;
export type GroupSkills = z.infer<typeof groupSkillsSchema>;
