import { z } from 'zod';

export const grantGroupIdSchema = z.string().regex(/\P{White_Space}/u);
const groupIdSchema = z.string().refine((value) => value.trim().length > 0, 'Enter a nonblank exact group ID');
const groupMetadataSchema = z.object({ label: z.string().trim().min(1).max(200), description: z.string().max(2000) }).strict();
export const groupMetadataResponseSchema = z.strictObject({
  group_id: z.string(), label: z.string(), description: z.string(), revision: z.int().positive()
});
export type GroupMetadata = z.infer<typeof groupMetadataResponseSchema>;
export const catalogueGroupSchema = groupMetadataResponseSchema.extend({ instance_id: z.string().regex(/^[0-9a-f]{32}$/) });
export const createGroupSchema = groupMetadataSchema.extend({ group_id: groupIdSchema }).strict();
export const updateGroupSchema = groupMetadataSchema.extend({ group_id: z.string(), expected_revision: z.number().int().positive() }).strict();
export type CreateGroup = z.infer<typeof createGroupSchema>;
export type UpdateGroup = z.infer<typeof updateGroupSchema>;
export const catalogueGroupsSchema = z.array(catalogueGroupSchema).refine((groups): boolean =>
  new Set(groups.map((group) => group.group_id)).size === groups.length &&
  new Set(groups.map((group) => group.instance_id)).size === groups.length
);
export const groupCatalogueResponseSchema = z.strictObject({ groups: catalogueGroupsSchema });
export type CatalogueGroup = z.infer<typeof catalogueGroupSchema>;
