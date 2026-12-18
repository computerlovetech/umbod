import { expect, test, vi } from 'vitest';
import { parseJsonText } from '#lib/admin/infrastructure/fetch.test-support.js';
import { GroupPermissionsState } from './group-permissions-state.svelte';

test('writes one atomic patch with the token from the original read, then reloads canonical grants', async (): Promise<void> => {
  const groupId = ' team/a +?& ';
  const path = '/api/admin/permissions/group-grants?group_id=%20team%2Fa%20%2B%3F%26%20';
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({ apiBaseUrl: '/api', mcpBaseUrl: 'http://localhost:8011' }))
    .mockResolvedValueOnce(Response.json({ group_id: groupId, resource_kind: 'all', grants: [] }, { headers: { 'Group-Instance': 'opaque:INSTANCE-a' } }))
    .mockResolvedValueOnce(Response.json({
      connectors: [{ connector_id: 'target', display_name: 'Target', direct_only: false, exposure: { revision: 0, policy: { mode: 'direct', groups: {} } } }],
      capabilities: [{ connector_id: 'target', capability_kind: 'tool', capability_key: 'read', display_name: 'Read' }]
    }))
    .mockResolvedValueOnce(Response.json({ items: [{ kind: 'downstream_mcp', status: 'available', connectors: [] }] }))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(Response.json({
      group_id: groupId,
      resource_kind: 'all',
      grants: [
        { resource: { kind: 'connector', connector_id: 'target' }, action: 'access' },
        { resource: { kind: 'connector_capability', connector_id: 'target', capability_kind: 'tool', capability_key: 'read' }, action: 'use' }
      ]
    }, { headers: { 'Group-Instance': 'opaque:INSTANCE-a' } }));

  const state = new GroupPermissionsState({
    groups: [{ groupId, label: 'Team', description: '', revision: 1 }],
    preloadedGroup: null,
    assignableTargets: [],
    exactMatchGuidance: ''
  }, null, groupId);
  try {
    await vi.waitFor(() => expect(state.editorStatus).toBe('ready'));
    state.setCapabilityPermission({ connectorId: 'target', kind: 'tool', key: 'read' }, true);
    await expect(state.save()).resolves.toBe(true);
    expect(fetch.mock.calls.slice(1).map(([url, request]) => [url, request?.method])).toEqual([
      [path, 'GET'],
      ['/api/admin/permissions/assignable-targets?include=exposure', 'GET'],
      ['/api/admin/connectors/inventory?kind=downstream_mcp', 'GET'],
      [path, 'PATCH'],
      [path, 'GET']
    ]);
    const patch = fetch.mock.calls[4][1];
    expect(new Headers(patch?.headers).get('Group-Instance')).toBe('opaque:INSTANCE-a');
    expect(parseJsonText(patch?.body)).toEqual({
      operation: 'patch_connectors',
      connectors: [{ connector_id: 'target', permission_status: 'enabled' }],
      capabilities: [{ connector_id: 'target', capability_kind: 'tool', capability_key: 'read', permission_status: 'enabled' }]
    });
    expect(state.hasUnsavedChanges).toBe(false);
    expect(state.toolIsGranted({ connectorId: 'target', operationName: 'read' })).toBe(true);
  } finally {
    state.dispose();
    fetch.mockRestore();
  }
});
