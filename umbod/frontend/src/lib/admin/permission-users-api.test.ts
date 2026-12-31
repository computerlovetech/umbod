import { describe, expect, it } from 'vitest';
import type { PermissionUserDirectory } from './permission-users';
import { AdminApi } from './infrastructure/admin-api';
import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration';
import { browserTransport } from './infrastructure/transport';
import { RecordingTransport } from './recording-transport.test-support';

function respondingWith(payload: unknown): PermissionUserDirectory {
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  const fetch = (): Promise<Response> => Promise.resolve(Response.json(payload));
  return new AdminApi(browserTransport({ configuration, fetch })).permissionUsers;
}

describe('permission user directory', (): void => {
  const signal = new AbortController().signal;
  const user = { user_id: '28e5381a5e824caaa40467139d683335', name: '' };
  const page = { users: [user], has_more: true };

  it('bounds and encodes profile searches separately from exact lookups', async (): Promise<void> => {
    const transport = new RecordingTransport([page, user]);
    const api = new AdminApi(transport).permissionUsers;
    await expect(api.searchUsers('A & B', signal)).resolves.toEqual(page);
    await expect(api.getUser(user.user_id, signal)).resolves.toEqual(user);
    expect(transport.requests).toMatchObject([
      { method: 'GET', path: '/admin/identity-directory/users?query=A+%26+B&limit=50', signal, privateSameOrigin: true },
      { method: 'GET', path: '/admin/identity-directory/users/' + user.user_id, signal, privateSameOrigin: true }
    ]);
  });

  it('rejects invalid requests before dispatch and rejects foreign or ambiguous responses', async (): Promise<void> => {
    const transport = new RecordingTransport([]);
    const api = new AdminApi(transport).permissionUsers;
    await expect(api.searchUsers('a'.repeat(1001), signal)).rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.getUser('../other', signal)).rejects.toMatchObject({ direction: 'outbound' });
    expect(transport.requests).toEqual([]);
    const other = { ...user, user_id: '70cb85e9b1874a1f90143c0e67c04bd1' };
    await expect(respondingWith(other).getUser(user.user_id, signal)).rejects.toMatchObject({ direction: 'inbound' });
    for (const users of [[user, user], [{ ...user, subject: 'private' }], [{ ...user, user_id: 'invalid' }]]) {
      await expect(respondingWith({ ...page, users }).searchUsers('', signal)).rejects.toMatchObject({ direction: 'inbound' });
    }
  });
});
