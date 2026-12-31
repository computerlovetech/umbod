import type { Transport } from '#lib/admin/infrastructure/transport.js';
import { directoryGroupsSchema, directoryQuerySchema, type DirectoryGroups, type DirectoryQuery } from './domain/schemas';
import type { IdentityGroupDirectory, IdentityObservation } from './port';

export const directoryPath = '/admin/identity-directory';

export function directorySearch({ query, limit }: DirectoryQuery): URLSearchParams {
  return new URLSearchParams({ query, limit: String(limit) });
}

export class IdentityObservationsRoute implements IdentityObservation {
  constructor(private readonly transport: Transport) {}
  observe(): Promise<void> {
    return this.transport.request({ method: 'POST', path: '/me/identity-observations', requestBody: { kind: 'absent' } });
  }
}
export class IdentityDirectoryGroupsRoute implements IdentityGroupDirectory {
  constructor(private readonly transport: Transport) {}
  list(query: DirectoryQuery): Promise<DirectoryGroups> {
    const search = directorySearch(directoryQuerySchema.parse(query));
    return this.transport.request({ method: 'GET', path: `${directoryPath}/groups?${search}`, outputSchema: directoryGroupsSchema });
  }
}
