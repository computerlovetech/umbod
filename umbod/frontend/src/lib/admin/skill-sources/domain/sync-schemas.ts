import { z } from 'zod';

const configurationVersion = z.int().positive();
const publicationVersion = z.int().nonnegative();
const skillCount = z.int().nonnegative();
const commitId = z.string().min(1);

export const publishedSkillSourceSchema = z.strictObject({
  kind: z.literal('published'),
  configuration_version: configurationVersion,
  publication_version: publicationVersion.positive(),
  commit_id: commitId,
  skill_count: skillCount
});

export const skillSourceSyncStatusSchema = z.strictObject({
  configuration_version: configurationVersion,
  published: z.discriminatedUnion('kind', [
    z.strictObject({ kind: z.literal('unpublished') }),
    publishedSkillSourceSchema
  ])
});

export const skillSourcePreviewCommandSchema = z.strictObject({
  expected_configuration_version: configurationVersion
});

export const skillSourceCandidateIdSchema = z.uuid();
export const skillSourcePreviewSchema = z.strictObject({
  candidate_id: skillSourceCandidateIdSchema,
  configuration_version: configurationVersion,
  publication_version: publicationVersion,
  commit_id: commitId,
  checked_at: z.iso.datetime({ offset: true }),
  skill_count: skillCount,
  diff: z.strictObject({
    added: z.array(z.string()),
    changed: z.array(z.string()),
    removed: z.array(z.string())
  })
});

export type PublishedSkillSource = z.infer<typeof publishedSkillSourceSchema>;
export type SkillSourceSyncStatus = z.infer<typeof skillSourceSyncStatusSchema>;
export type SkillSourcePreviewCommand = z.infer<typeof skillSourcePreviewCommandSchema>;
export type SkillSourcePreview = z.infer<typeof skillSourcePreviewSchema>;
