import { directoryPath, directorySearch } from '../identity-directory/http-route';
import { SchemaValidationError, type Transport } from './infrastructure/transport';
import {
  permissionUserIdSchema,
  permissionUserLimit,
  permissionUserQuerySchema,
  permissionUserSchema,
  permissionUsersSchema,
  type PermissionUser,
  type PermissionUsers,
  type PermissionUserDirectory
} from './permission-users';

const usersPath = `${directoryPath}/users`;

export class PermissionUsersRoute implements PermissionUserDirectory {
  constructor(private readonly transport: Transport) {}

  async searchUsers(query: string, signal: AbortSignal): Promise<PermissionUsers> {
    const parsed = permissionUserQuerySchema.safeParse(query);
    if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
    const params = directorySearch({ query: parsed.data, limit: permissionUserLimit });
    return this.transport.request({
      method: 'GET', path: `${usersPath}?${params}`, signal, privateSameOrigin: true, outputSchema: permissionUsersSchema
    });
  }

  async getUser(id: string, signal: AbortSignal): Promise<PermissionUser> {
    const parsed = permissionUserIdSchema.safeParse(id);
    if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
    return this.transport.request({
      method: 'GET', path: `${usersPath}/${parsed.data}`, signal, privateSameOrigin: true,
      outputSchema: permissionUserSchema.refine(({ user_id }): boolean => user_id === parsed.data)
    });
  }
}
