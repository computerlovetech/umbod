import { expect, test, vi } from 'vitest';
import { inventorySummaryFixture } from '#lib/admin/personal-mcp-servers/fixtures.test-support.js';
import { parseJsonText } from '#lib/admin/infrastructure/fetch.test-support.js';
import { BrowserGroupPermissionsLoader } from './group-permissions-loader';
import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
import { GroupPermissionsState } from './group-permissions-state.svelte';

test('writes one atomic patch with the catalogue instance, then reloads canonical grants', async (): Promise<void> => {
  const groupId = ' team/a +?& ';
  const recipient = { group_id: groupId, target: { kind: 'group', target_id: 'a'.repeat(32) } };
  const path = '/api/admin/permissions/targets/group/' + recipient.target.target_id + '/connector-grants';
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({ apiBaseUrl: '/api', mcpBaseUrl: 'http://localhost:8011' }))
    .mockResolvedValueOnce(Response.json({ ...recipient, connectors: ['missing'], direct: [] }))
    .mockResolvedValueOnce(Response.json({
      connectors: ['target', 'personal'].map((connector_id) => ({
        connector_id, display_name: connector_id, icon_url: '', direct_only: false, exposure: { revision: 0, default_mode: 'direct' }
      })),
      capabilities: [{ connector_id: 'target', capability_kind: 'tool', capability_key: 'read', display_name: 'Read', description: 'Read notes' }]
    }))
    .mockResolvedValueOnce(Response.json({ items: [{ kind: 'downstream_mcp', status: 'available', connectors: [
      inventorySummaryFixture('missing'), { ...inventorySummaryFixture('personal'), publication_status: 'published' }
    ] }] }))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(Response.json({
      ...recipient, connectors: ['target'],
      direct: [{ connector_id: 'target', capability_kind: 'tool', capability_key: 'read' }]
    }));

  const api = adminApi().permissionTargets;
  const state = new GroupPermissionsState(recipient, new BrowserGroupPermissionsLoader(api), api);
  try {
    await vi.waitFor(() => expect(state.editorStatus).toBe('ready'));
    expect(state.unavailableGrantedConnectors).toEqual([{ id: 'missing', status: 'Unpublished', displayName: 'Personal server' }]);
    expect(state.connectors.find((item) => item.id === 'personal')?.personal).toBe(true);
    state.setCapabilityPermission({ connectorId: 'target', kind: 'tool', key: 'read' }, true);
    await expect(state.save()).resolves.toBe(true);
    expect(fetch.mock.calls.slice(1).map(([url, request]) => [url, request?.method])).toEqual([
      [path, 'GET'],
      ['/api/admin/permissions/assignable-targets', 'GET'],
      ['/api/admin/connectors/inventory?kind=downstream_mcp', 'GET'],
      [path, 'PATCH'],
      [path, 'GET']
    ]);
    const patch = fetch.mock.calls[4][1];

    expect(parseJsonText(patch?.body)).toEqual({
      operation: 'patch_connectors',
      connectors: [{ connector_id: 'target', permission_status: 'enabled' }],
      capabilities: [{ connector_id: 'target', capability_kind: 'tool', capability_key: 'read', permission_status: 'enabled' }]
    });
    expect(state.hasUnsavedChanges).toBe(false);
    expect(state.capabilityIsGranted({ connectorId: 'target', kind: 'tool', key: 'read' })).toBe(true);
  } finally {
    state.dispose();
    fetch.mockRestore();
  }
});
