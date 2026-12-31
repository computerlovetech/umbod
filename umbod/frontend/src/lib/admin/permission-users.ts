import { z } from 'zod';

export const permissionUserIdSchema = z.string().regex(/^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$/);
export const permissionUserQuerySchema = z.string().max(1000);
export const permissionUserSchema = z.strictObject({ user_id: permissionUserIdSchema, name: z.string() });
export const permissionUserLimit = 50;
export const permissionUsersSchema = z.strictObject({
  users: z.array(permissionUserSchema).max(permissionUserLimit).refine((users): boolean =>
    new Set(users.map(({ user_id }) => user_id)).size === users.length
  ),
  has_more: z.boolean()
});
export type PermissionUser = z.infer<typeof permissionUserSchema>;
export type PermissionUsers = z.infer<typeof permissionUsersSchema>;

export interface PermissionUserDirectory {
  searchUsers(query: string, signal: AbortSignal): Promise<PermissionUsers>;
  getUser(id: string, signal: AbortSignal): Promise<PermissionUser>;
}
