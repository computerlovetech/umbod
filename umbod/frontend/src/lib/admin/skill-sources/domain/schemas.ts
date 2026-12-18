import { z } from 'zod';

const connectionId = z.string().regex(/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/);
const publicAccess = z.object({ type: z.literal('public') });
const appAccess = z.object({ type: z.literal('github_app'), connection_id: connectionId });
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
  access: z.discriminatedUnion('type', [publicAccess.strict(), appAccess.strict()])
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
const sourceIdentity = z.object({
  name: skillSourceNameSchema,
  id: skillSourceIdSchema,
  configuration_version: version
});
export const skillSourceSchema = sourceIdentity.extend({
  type: z.literal('github'),
  config: z.object({
    ...githubConfiguration.shape,
    access: z.discriminatedUnion('type', [publicAccess, appAccess])
  })
});
export const skillSourceListItem = sourceIdentity.extend({
  type: z.string().regex(/\S/),
  config: z.looseObject({})
}).transform(({ type, config, ...identity }, context) => {
  if (type !== 'github') return { ...identity, type: 'unsupported' as const, provider: type };
  const result = skillSourceSchema.shape.config.safeParse(config);
  if (!result.success) {
    for (const issue of result.error.issues) context.addIssue({ ...issue, path: ['config', ...issue.path] });
    return z.NEVER;
  }
  return { ...identity, type, config: result.data } as const;
});
export const skillSourceListSchema = z.object({ items: z.array(skillSourceListItem), page: z.never().optional() });
export type SkillSourceListItem = z.infer<typeof skillSourceListItem>;

export const skillSourceValidationSchema = z.literal(true);

export type SkillSourceDefinition = z.infer<typeof skillSourceDefinitionSchema>;
export type SkillSourceType = SkillSourceDefinition['type'];
export type DeleteSkillSource = z.infer<typeof deleteSkillSourceSchema>;
export type ReplaceSkillSource = z.infer<typeof replaceSkillSourceSchema>;
export type SkillSource = z.infer<typeof skillSourceSchema>;
