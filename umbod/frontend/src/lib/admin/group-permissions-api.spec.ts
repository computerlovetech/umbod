import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration';
import { describe, expect, test, vi } from 'vitest';
import { fetchUrl, parseJsonText } from './infrastructure/fetch.test-support';
import { browserTransport, SchemaValidationError, type Transport, type TransportRequest } from './infrastructure/transport';
import {
  GroupPermissionsApi,
  loadGroupPermissions,
  registerPermissionGroup
} from './group-permissions-api';
import { groupGrantSnapshotResponseSchema, patchConnectorPermissionsRequestSchema, permissionSetDifference } from './group-permissions';

function recordingTransport(): { transport: Transport; calls: TransportRequest<unknown>[] } {
  const calls: TransportRequest<unknown>[] = [];
  const transport: Transport = {
    async request(opts) {
      calls.push(opts);
      if (opts.outputSchema === undefined) return undefined as never;
      if (opts.path.endsWith('/assignable-targets?include=exposure')) return opts.outputSchema.parse({ connectors: [], capabilities: [] });
      if (opts.path === '/admin/groups') return opts.outputSchema.parse({ groups: [] });
      return opts.outputSchema.parse({ body: { group_id: 'team a', resource_kind: 'all', grants: [] }, headers: { 'Group-Instance': 'instance-A' } });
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
    expect(calls[1]).toMatchObject({ method: 'GET', path: '/admin/permissions/group-grants?group_id=team%20a' });
    expect(calls[1].outputSchema).toBe(groupGrantSnapshotResponseSchema);
    expect(calls[2]).toMatchObject({ method: 'GET', path: '/admin/permissions/assignable-targets?include=exposure' });
  });

  test.each(['.', '..', ' Group / value +?& '])('addresses exact group %s through query parameters', async (groupId): Promise<void> => {
    const { transport, calls } = recordingTransport();
    const api = new GroupPermissionsApi(transport);
    await api.permissions.get(groupId);
    await api.permissions.patchConnectors(groupId, 'instance-A', { connectors: [{ connector_id: 'c1', permission_status: 'enabled' }], capabilities: [] });
    expect(calls.map(({ method, path }) => [method, path])).toEqual([
      ['GET', `/admin/permissions/group-grants?group_id=${encodeURIComponent(groupId)}`],
      ['PATCH', `/admin/permissions/group-grants?group_id=${encodeURIComponent(groupId)}`]
    ]);
  });

  test('reads all grants in one request and projects only connector permissions without changing identifiers', async (): Promise<void> => {
    const groupId = ' Team / A ';
    const connectorId = ' Connector : A ';
    const capabilityKey = ' URI://Reports/{ID} ';
    const id = 'a65a7c40-6b59-43bb-8c68-4b225f3392af';
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(jsonResponse({
      group_id: groupId,
      resource_kind: 'all',
      grants: [
        { resource: { kind: 'skill', source_id: id, name: 'write-report' }, action: 'use' },
        { resource: { kind: 'connector', connector_id: connectorId }, action: 'access' },
        { resource: { kind: 'filesystem_node', node_id: id, issuer: 'owner', scope: 'node_only' }, action: 'read' },
        { resource: { kind: 'connector_capability', connector_id: 'capability-only', capability_kind: 'resource_template', capability_key: capabilityKey }, action: 'use' },
        { resource: { kind: 'filesystem_namespace', namespace_id: id, root_node_id: id, issuer: 'owner', scope: 'recursive' }, action: 'discover' }
      ]
    }, { headers: { 'gRoUp-InStAnCe': 'opaque-INSTANCE:A' } }));

    await expect(apiFromFetch(fetch).permissions.get(groupId)).resolves.toEqual({
      groupId,
      groupInstance: 'opaque-INSTANCE:A',
      connectorIds: [connectorId],
      capabilities: [{ connectorId: 'capability-only', kind: 'resource_template', key: capabilityKey }]
    });
    expect(fetch).toHaveBeenCalledExactlyOnceWith(
      '/api/admin/permissions/group-grants?group_id=%20Team%20%2F%20A%20',
      expect.objectContaining({ method: 'GET' })
    );
  });

  test.each([
    { resource: { kind: 'connector', connector_id: 'c1' }, action: 'use' },
    { resource: { kind: 'connector_capability', connector_id: 'c1', capability_kind: 'tool' }, action: 'use' },
    { resource: { kind: 'filesystem_node', node_id: 'a65a7c40-6b59-43bb-8c68-4b225f3392af', scope: 'node_only' }, action: 'read' }
  ])('rejects malformed $resource.kind grants as inbound validation errors', async (grant): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(jsonResponse({
      group_id: 'g1', resource_kind: 'all', grants: [grant]
    }));

    const result = apiFromFetch(fetch).permissions.get('g1');
    await expect(result).rejects.toBeInstanceOf(SchemaValidationError);
    await expect(result).rejects.toMatchObject({ direction: 'inbound' });
  });

  test('registration carries the exact group id in JSON', async (): Promise<void> => {
    const { transport, calls } = recordingTransport();
    const api = new GroupPermissionsApi(transport);
    await api.permissions.register('team a');

    expect(calls[0]).toMatchObject({ method: 'POST', path: '/admin/groups', body: { group_id: 'team a' } });
  });

  test('patch sends a single atomic connector and capability update with the snapshot token', async (): Promise<void> => {
    const { transport, calls } = recordingTransport();
    const changes = {
      connectors: [{ connector_id: 'c1', permission_status: 'disabled' as const }],
      capabilities: [{ connector_id: 'c1', capability_kind: 'tool' as const, capability_key: 'read', permission_status: 'disabled' as const }]
    };
    await new GroupPermissionsApi(transport).permissions.patchConnectors('g1', 'instance-A', changes);

    expect(calls).toHaveLength(1);
    expect(calls[0]).toMatchObject({
      method: 'PATCH',
      path: '/admin/permissions/group-grants?group_id=g1',
      conditionalHeaders: { 'Group-Instance': 'instance-A' },
      expectedStatus: 204,
      body: { operation: 'patch_connectors', ...changes }
    });
    expect(calls[0].inputSchema).toBe(patchConnectorPermissionsRequestSchema);
  });
});

describe('loadGroupPermissions', () => {
  test('loads summaries before preloading the first group and targets', async () => {
    const fetch = vi.fn(async (input: RequestInfo | URL) => {
      const path = fetchUrl(input);
      if (path.endsWith('/groups')) return jsonResponse({ groups: [{ group_id: 'g1', label: 'g1', description: '', revision: 1 }, { group_id: 'g2', label: 'g2', description: '', revision: 1 }] });
      if (path.endsWith('/group-grants?group_id=g1')) return jsonResponse({ group_id: 'g1', resource_kind: 'all', grants: [] });
      return jsonResponse({ connectors: [], capabilities: [] });
    });

    const data = await loadGroupPermissions(apiFromFetch(fetch));

    expect(data.groups).toEqual([{ groupId: 'g1', label: 'g1', description: '', revision: 1 }, { groupId: 'g2', label: 'g2', description: '', revision: 1 }]);
    expect(data.preloadedGroup).toEqual({ groupId: 'g1', connectorIds: [], capabilities: [] });
    expect(fetch.mock.calls.map(([input]) => fetchUrl(input))).toEqual([
      '/api/admin/groups',
      '/api/admin/permissions/group-grants?group_id=g1',
      '/api/admin/permissions/assignable-targets?include=exposure'
    ]);
  });

  test('preserves URL and data URL icons and accepts empty or missing icons without fetching inventory', async (): Promise<void> => {
    const url = 'https://example.com/reports.svg';
    const dataUrl = 'data:image/svg+xml;base64,PHN2Zy8+';
    const sdkId = 'sdk:6a31e80e-b646-4cb5-9b32-d59dd6281d9b';
    const fetch = vi.fn(async (input: RequestInfo | URL): Promise<Response> => {
      if (fetchUrl(input) === '/api/admin/permissions/assignable-targets?include=exposure') {
        return jsonResponse({
          connectors: [
            { connector_id: 'reports', display_name: 'Reports', icon_url: url },
            { connector_id: 'mail', display_name: 'Mail', icon_url: dataUrl },
            { connector_id: sdkId, display_name: 'SDK', icon_url: dataUrl },
            { connector_id: 'calendar', display_name: 'Calendar', icon_url: '' },
            { connector_id: 'legacy', display_name: 'Legacy' },
            { connector_id: 'null-icon', display_name: 'Null icon', icon_url: null }
          ].map((connector) => ({ ...connector, direct_only: false, exposure: { revision: 0, policy: { mode: 'direct', groups: {} } } })),
          capabilities: [{ connector_id: 'reports', capability_kind: 'tool', capability_key: 'read', display_name: 'Read reports' }]
        });
      }
      return new Response(null, { status: 404 });
    });

    const targets = await apiFromFetch(fetch).permissions.listAssignableTargets();

    expect(targets.map(({ id, iconUrl }) => [id, iconUrl])).toEqual([
      ['reports', url],
      ['mail', dataUrl],
      [sdkId, dataUrl],
      ['calendar', ''],
      ['legacy', undefined],
      ['null-icon', undefined]
    ]);
    expect(targets[0]?.capabilities).toEqual([{ kind: 'tool', key: 'read', label: 'Read reports', description: '' }]);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  test('rejects external icons for managed assignment targets', async (): Promise<void> => {
    const fetch = vi.fn().mockResolvedValue(jsonResponse({
      connectors: [{
        connector_id: 'sdk:6a31e80e-b646-4cb5-9b32-d59dd6281d9b', display_name: 'SDK',
        icon_url: 'https://external.test/icon.svg', direct_only: false, exposure: { revision: 0, policy: { mode: 'direct', groups: {} } }
      }],
      capabilities: []
    }));
    await expect(apiFromFetch(fetch).permissions.listAssignableTargets()).rejects.toThrow(SchemaValidationError);
  });

  test('keeps blank legacy catalogue identities out of connector selection', async (): Promise<void> => {
    const fetch = vi.fn(async (input: RequestInfo | URL): Promise<Response> => {
      const path = fetchUrl(input);
      if (path.endsWith('/groups')) return jsonResponse({ groups: [{ group_id: '', label: 'Legacy group', description: '', revision: 1 }, { group_id: ' ', label: 'Legacy group', description: '', revision: 1 }, { group_id: 'valid', label: 'valid', description: '', revision: 1 }] });
      if (path.endsWith('/group-grants?group_id=valid')) return jsonResponse({ group_id: 'valid', resource_kind: 'all', grants: [] });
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

  test('recognizes the stale instance code and sends no retry', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(
      jsonResponse({ detail: { code: 'group_instance_changed' } }, { status: 409 })
    );
    await expect(apiFromFetch(fetch).permissions.patchConnectors('g1', 'old-instance', {
      connectors: [{ connector_id: 'c1', permission_status: 'enabled' }],
      capabilities: []
    })).resolves.toBe('group_instance_changed');
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  test('blocks a mixed wildcard addition before transport but permits cleanup alongside downstream grants', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(new Response(null, { status: 204 }));
    const api = apiFromFetch(fetch);
    const id = 'sdk:ffde2caa-90a0-4b14-a533-71eff5238487';
    const downstream = { connector_id: 'calendar', permission_status: 'enabled' } as const;
    await expect(api.permissions.patchConnectors('g1', 'instance-A', {
      connectors: [downstream, { connector_id: id, permission_status: 'enabled' }], capabilities: []
    })).rejects.toMatchObject({ direction: 'outbound' });
    expect(fetch).not.toHaveBeenCalled();
    await expect(api.permissions.patchConnectors('g1', 'instance-A', {
      connectors: [downstream, { connector_id: id, permission_status: 'disabled' }], capabilities: []
    })).resolves.toBe('saved');
  });

  test('does not send a patch with a missing group identity', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    await expect(apiFromFetch(fetch).permissions.patchConnectors('g1', '', {
      connectors: [{ connector_id: 'c1', permission_status: 'enabled' }],
      capabilities: []
    })).rejects.toMatchObject({ direction: 'outbound' });
    expect(fetch).not.toHaveBeenCalled();
  });

  test('patch returns saved after a bodyless 204 response', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(async () => new Response(null, { status: 204 }));
    const changes = {
      connectors: [],
      capabilities: [{ connector_id: 'c1', capability_kind: 'tool' as const, capability_key: 'op', permission_status: 'enabled' as const }]
    };

    await expect(apiFromFetch(fetch).permissions.patchConnectors('g1', 'instance-A', changes)).resolves.toBe('saved');
    expect(fetch).toHaveBeenCalledExactlyOnceWith(
      '/api/admin/permissions/group-grants?group_id=g1',
      expect.objectContaining({ method: 'PATCH', redirect: 'error' })
    );
    expect(new Headers(fetch.mock.calls[0][1]?.headers).get('Group-Instance')).toBe('instance-A');
    expect(parseJsonText(fetch.mock.calls[0][1]?.body)).toEqual({ operation: 'patch_connectors', ...changes });
  });
});
