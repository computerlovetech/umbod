import { expect, test, vi } from 'vitest';
import { BrowserGroupPermissionsSaver } from './group-permissions-saver';


test('reloads connector grants from the canonical endpoint after saving', async (): Promise<void> => {
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(Response.json({ apiBaseUrl: '/api', mcpBaseUrl: 'http://localhost:8011' }))
    .mockResolvedValueOnce(Response.json({ status: 'applied' }))
    .mockResolvedValueOnce(Response.json({
      group_id: 'team/a',
      resource_kind: 'all',
      grants: [{ resource: { kind: 'connector', connector_id: 'target' }, action: 'access' }]
    }));

  try {
    await expect(new BrowserGroupPermissionsSaver().save('team/a', {
      connectors: [{ connector_id: 'target', permission_status: 'enabled' }], capabilities: []
    })).resolves.toEqual({ groupId: 'team/a', connectorIds: ['target'], capabilities: [] });
    expect(fetch.mock.calls.slice(1).map(([url, request]) => [url, request?.method])).toEqual([
      ['/api/admin/permissions/group-permissions?group_id=team%2Fa', 'PUT'],
      ['/api/admin/permissions/group-grants?group_id=team%2Fa', 'GET']
    ]);
  } finally {
    fetch.mockRestore();
  }
});
