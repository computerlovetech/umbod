import { z } from 'zod';
import { gitHubRepositoryUrlSchema, skillSourceNameInputSchema, skillSourceNameSchema } from './schemas.js';

export const githubAppConnectionIdSchema = z.uuid();
const identifier = z.int().positive();
const connectionMetadata = {
  repository_url: gitHubRepositoryUrlSchema,
  repository_id: identifier,
  app_id: identifier,
  installation_id: identifier
};

export const githubAppConnectionKeySchema = z.strictObject({
  private_key: z.string().max(16_384).refine((value: string): boolean => value.trim().length > 0)
});
export const createGitHubAppConnectionSchema = githubAppConnectionKeySchema.extend({
  ...connectionMetadata,
  name: skillSourceNameInputSchema
});
export const githubAppConnectionSchema = z.strictObject({
  ...connectionMetadata,
  id: githubAppConnectionIdSchema,
  name: skillSourceNameSchema
});
export const githubAppConnectionListSchema = z.strictObject({ items: z.array(githubAppConnectionSchema) });

export type GitHubAppConnection = Readonly<z.infer<typeof githubAppConnectionSchema>>;
export type CreateGitHubAppConnection = z.infer<typeof createGitHubAppConnectionSchema>;
export type GitHubAppConnectionKey = z.infer<typeof githubAppConnectionKeySchema>;
