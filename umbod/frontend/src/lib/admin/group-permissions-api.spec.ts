import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration';
import { describe, expect, test, vi } from 'vitest';
import { fetchUrl, parseJsonText } from './infrastructure/fetch.test-support';
import { browserTransport, type Transport, type TransportRequest } from './infrastructure/transport';
import {
  GroupPermissionsApi,
  deletePermissionGroup,
  loadGroupPermissions,
  registerPermissionGroup,
  updateGroupPermissions
} from './group-permissions-api';
import { permissionSetDifference, updateGroupPermissionsRequestSchema } from './group-permissions';

function recordingTransport(): { transport: Transport; calls: TransportRequest<unknown>[] } {
  const calls: TransportRequest<unknown>[] = [];
  const transport: Transport = {
    async request(opts) {
      calls.push(opts);
      if (opts.path.endsWith('/assignable-targets')) return { connectors: [], capabilities: [] } as never;
      if (opts.path === '/admin/groups') return { groups: [] } as never;
      if (opts.method === 'GET') return { group_id: 'team a', connector_ids: [], capabilities: [] } as never;
      return undefined as never;
    }
  };
  return { transport, calls };
}

function apiFromFetch(fetch: ReturnType<typeof vi.fn>): GroupPermissionsApi {
  return new GroupPermissionsApi(browserTransport({ fetch: fetch as unknown as typeof globalThis.fetch, configuration: new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: 'http://localhost:8011' }) }));
}

function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
    ...init
  });
}

describe('GroupPermissionsApi route contracts', () => {
  test('list, get, and listAssignableTargets target the admin endpoints', async (): Promise<void> => {
    const { transport, calls } = recordingTransport();
    const api = new GroupPermissionsApi(transport);
    await api.permissions.list();
    await api.permissions.get('team a');
    await api.permissions.listAssignableTargets();

    expect(calls[0]).toMatchObject({ method: 'GET', path: '/admin/groups' });
    expect(calls[1]).toMatchObject({ method: 'GET', path: '/admin/permissions/group-permissions?group_id=team%20a' });
    expect(calls[2]).toMatchObject({ method: 'GET', path: '/admin/permissions/assignable-targets' });
  });

  test.each(['.', '..', ' group / value '])('addresses exact group %s through query parameters', (groupId): void => {
    const { transport, calls } = recordingTransport();
    const api = new GroupPermissionsApi(transport);
    void api.permissions.get(groupId);
    void api.permissions.update(groupId, { connectors: [{ connector_id: 'c1', permission_status: 'enabled' }], capabilities: [] });
    expect(calls.map((call) => call.path)).toEqual([
      `/admin/permissions/group-permissions?group_id=${encodeURIComponent(groupId)}`,
      `/admin/permissions/group-permissions?group_id=${encodeURIComponent(groupId)}`
    ]);
  });

  test('register and delete carry the exact group id in JSON', async (): Promise<void> => {
    const { transport, calls } = recordingTransport();
    const api = new GroupPermissionsApi(transport);
    await Promise.all([api.permissions.register('team a'), api.permissions.delete('team a')]);

    expect(calls[0]).toMatchObject({ method: 'POST', path: '/admin/groups', body: { group_id: 'team a' } });
    expect(calls[1]).toMatchObject({ method: 'DELETE', path: '/admin/groups', body: { group_id: 'team a' } });
  });

  test('update PUTs only changed permissions to the partial endpoint', async (): Promise<void> => {
    const { transport, calls } = recordingTransport();
    const changes = { connectors: [{ connector_id: 'c1', permission_status: 'disabled' as const }], capabilities: [] };
    await new GroupPermissionsApi(transport).permissions.update('g1', changes);

    expect(calls[0]).toMatchObject({
      method: 'PUT',
      path: '/admin/permissions/group-permissions?group_id=g1',
      body: changes
    });
    expect(calls[0].inputSchema).toBe(updateGroupPermissionsRequestSchema);
  });
});

describe('loadGroupPermissions', () => {
  test('loads summaries before preloading the first group and targets', async () => {
    const fetch = vi.fn(async (input: RequestInfo | URL) => {
      const path = fetchUrl(input);
      if (path.endsWith('/groups')) return jsonResponse({ groups: [{ group_id: 'g1', label: 'g1', description: '', revision: 1 }, { group_id: 'g2', label: 'g2', description: '', revision: 1 }] });
      if (path.endsWith('/group-permissions?group_id=g1')) return jsonResponse({ group_id: 'g1', connector_ids: [], capabilities: [] });
      return jsonResponse({ connectors: [], capabilities: [] });
    });

    const data = await loadGroupPermissions(apiFromFetch(fetch));

    expect(data.groups).toEqual([{ groupId: 'g1', label: 'g1', description: '', revision: 1 }, { groupId: 'g2', label: 'g2', description: '', revision: 1 }]);
    expect(data.preloadedGroup).toEqual({ groupId: 'g1', connectorIds: [], capabilities: [] });
    expect(fetch.mock.calls.map(([input]) => fetchUrl(input))).toEqual([
      '/api/admin/groups',
      '/api/admin/permissions/group-permissions?group_id=g1',
      '/api/admin/permissions/assignable-targets'
    ]);
  });

  test('preserves URL and data URL icons and accepts empty or missing icons without fetching inventory', async (): Promise<void> => {
    const url = 'https://example.com/reports.svg';
    const dataUrl = 'data:image/svg+xml;base64,PHN2Zy8+';
    const fetch = vi.fn(async (input: RequestInfo | URL): Promise<Response> => {
      if (fetchUrl(input) === '/api/admin/permissions/assignable-targets') {
        return jsonResponse({
          connectors: [
            { connector_id: 'reports', display_name: 'Reports', icon_url: url },
            { connector_id: 'mail', display_name: 'Mail', icon_url: dataUrl },
            { connector_id: 'calendar', display_name: 'Calendar', icon_url: '' },
            { connector_id: 'legacy', display_name: 'Legacy' },
            { connector_id: 'null-icon', display_name: 'Null icon', icon_url: null }
          ],
          capabilities: [{ connector_id: 'reports', capability_kind: 'tool', capability_key: 'read', display_name: 'Read reports' }]
        });
      }
      return new Response(null, { status: 404 });
    });

    const targets = await apiFromFetch(fetch).permissions.listAssignableTargets();

    expect(targets.map(({ id, iconUrl }) => [id, iconUrl])).toEqual([
      ['reports', url],
      ['mail', dataUrl],
      ['calendar', ''],
      ['legacy', undefined],
      ['null-icon', undefined]
    ]);
    expect(targets[0]?.capabilities).toEqual([{ kind: 'tool', key: 'read', label: 'Read reports', description: '' }]);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  test('keeps blank legacy catalogue identities out of connector selection', async (): Promise<void> => {
    const fetch = vi.fn(async (input: RequestInfo | URL): Promise<Response> => {
      const path = fetchUrl(input);
      if (path.endsWith('/groups')) return jsonResponse({ groups: [{ group_id: '', label: 'Legacy group', description: '', revision: 1 }, { group_id: ' ', label: 'Legacy group', description: '', revision: 1 }, { group_id: 'valid', label: 'valid', description: '', revision: 1 }] });
      if (path.endsWith('?group_id=valid')) return jsonResponse({ group_id: 'valid', connector_ids: [], capabilities: [] });
      return jsonResponse({ connectors: [], capabilities: [] });
    });
    const data = await loadGroupPermissions(apiFromFetch(fetch));
    expect(data.groups).toEqual([{ groupId: 'valid', label: 'valid', description: '', revision: 1 }]);
    expect(data.preloadedGroup?.groupId).toBe('valid');
    expect(fetch).toHaveBeenCalledTimes(3);
  });

  test('does not load detail or targets when there are no groups', async () => {
    const fetch = vi.fn(async () => jsonResponse({ groups: [] }));

    await expect(loadGroupPermissions(apiFromFetch(fetch))).resolves.toMatchObject({ preloadedGroup: null, assignableTargets: [] });
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});

describe('registerPermissionGroup', () => {
  test('returns registered on success', async () => {
    const fetch = vi.fn(async () => jsonResponse({}));
    await expect(registerPermissionGroup(apiFromFetch(fetch), 'g1')).resolves.toEqual({
      status: 'registered',
      groupId: 'g1'
    });
  });

  test('returns rejected with message on a 409 conflict', async () => {
    const fetch = vi.fn(async () => jsonResponse({ message: 'already exists' }, { status: 409, statusText: 'Conflict' }));
    await expect(registerPermissionGroup(apiFromFetch(fetch), 'g1')).resolves.toEqual({
      status: 'rejected',
      groupId: 'g1',
      message: 'already exists'
    });
  });

  test('returns failed on a server error', async () => {
    const fetch = vi.fn(async () => new Response('', { status: 500, statusText: 'Server Error' }));
    await expect(registerPermissionGroup(apiFromFetch(fetch), 'g1')).resolves.toEqual({
      status: 'failed',
      groupId: 'g1',
      message: 'Permission group could not be registered'
    });
  });
});

describe('deletePermissionGroup', () => {
  test('returns deleted on success', async () => {
    const fetch = vi.fn(async () => jsonResponse({}));
    await expect(deletePermissionGroup(apiFromFetch(fetch), 'g1')).resolves.toEqual({
      status: 'deleted',
      groupId: 'g1'
    });
  });
});

describe('partial group permission updates', () => {
  test('connector removal explicitly disables its connector and capabilities without including unchanged targets', () => {
    expect(permissionSetDifference(
      {
        groupId: 'g1',
        connectorIds: ['gmail', 'slack'],
        capabilities: [
          { connectorId: 'gmail', kind: 'tool', key: 'read' },
          { connectorId: 'slack', kind: 'tool', key: 'read' }
        ]
      },
      {
        groupId: 'g1',
        connectorIds: ['slack'],
        capabilities: [{ connectorId: 'slack', kind: 'tool', key: 'read' }]
      }
    )).toEqual({
      connectors: [{ connector_id: 'gmail', permission_status: 'disabled' }],
      capabilities: [{ connector_id: 'gmail', capability_kind: 'tool', capability_key: 'read', permission_status: 'disabled' }]
    });
  });

  test('update returns saved after sending the changed-only payload', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(async () => jsonResponse({
      status: 'applied',
      group_id: 'g1',
      clients_notified: true
    }));
    const changes = {
      connectors: [],
      capabilities: [{ connector_id: 'c1', capability_kind: 'tool' as const, capability_key: 'op', permission_status: 'enabled' as const }]
    };

    await expect(updateGroupPermissions(apiFromFetch(fetch), 'g1', changes)).resolves.toEqual({ status: 'saved', groupId: 'g1' });
    expect(fetch.mock.calls[0][0]).toBe('/api/admin/permissions/group-permissions?group_id=g1');
    expect(parseJsonText(fetch.mock.calls[0][1]?.body)).toEqual(changes);
  });
});
