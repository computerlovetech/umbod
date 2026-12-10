import { z } from 'zod';

const connectionId = z.string().regex(/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/);
const access = z.discriminatedUnion('type', [
  z.strictObject({ type: z.literal('public') }),
  z.strictObject({ type: z.literal('github_app'), connection_id: connectionId })
]);
export const gitHubRepositoryUrlSchema = z.string()
  .trim()
  .regex(/^https:\/\/github\.com\/[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?\/[a-z0-9_.-]{1,100}\/?$/i)
  .refine((value: string): boolean => !/\/(?:\.{1,2}|[^/]*\.git)\/?$/i.test(value));
export function repositoryIdentity(url: string): string {
  return url.trim().replace(/\/$/u, '').toLowerCase();
}

const version = z.int().positive();
export const skillSourceIdSchema = z.uuid();
const githubConfiguration = z.strictObject({
  repository_url: gitHubRepositoryUrlSchema,
  ref: z.string().min(1).max(255),
  directory: z.string().min(1).max(1024),
  access
});

export const skillSourceNameSchema = z.string().min(1).refine((value: string): boolean => [...value].length <= 120);
export const skillSourceNameInputSchema = z.string()
  .transform((value: string): string => value.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, ''))
  .pipe(skillSourceNameSchema);

export const skillSourceDefinitionSchema = z.strictObject({
  name: skillSourceNameInputSchema,
  type: z.literal('github'),
  config: githubConfiguration
});
export const deleteSkillSourceSchema = z.strictObject({ expected_configuration_version: version });
export const replaceSkillSourceSchema = skillSourceDefinitionSchema.extend({
  expected_configuration_version: version
});
export const skillSourceSchema = skillSourceDefinitionSchema.extend({
  name: skillSourceNameSchema,
  id: skillSourceIdSchema,
  configuration_version: version
});
export const skillSourceListSchema = z.strictObject({ items: z.array(skillSourceSchema) });
export const skillSourceTypesSchema = z.strictObject({
  items: z.array(z.strictObject({ type: z.literal('github') }))
});

export const skillSourceValidationSchema = z.literal(true);

export type SkillSourceDefinition = z.infer<typeof skillSourceDefinitionSchema>;
export type SkillSourceType = SkillSourceDefinition['type'];
export type DeleteSkillSource = z.infer<typeof deleteSkillSourceSchema>;
export type ReplaceSkillSource = z.infer<typeof replaceSkillSourceSchema>;
export type SkillSource = z.infer<typeof skillSourceSchema>;
