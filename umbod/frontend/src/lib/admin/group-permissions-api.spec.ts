import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration';
import { describe, expect, test, vi } from 'vitest';
import { browserTransport, SchemaValidationError } from './infrastructure/transport';
import { AdminApi } from './infrastructure/admin-api';

function apiFromFetch(fetch: typeof globalThis.fetch): AdminApi {
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: 'http://localhost:8011' });
  return new AdminApi(browserTransport({ fetch, configuration }));
}

describe('permission catalogue and assignable targets', () => {
  test('preserves URL and data URL icons and accepts empty icons without fetching inventory', async (): Promise<void> => {
    const url = 'https://example.com/reports.svg';
    const dataUrl = 'data:image/svg+xml;base64,PHN2Zy8+';
    const sdkId = 'sdk:6a31e80e-b646-4cb5-9b32-d59dd6281d9b';
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({
      connectors: [
        { connector_id: 'reports', display_name: 'Reports', icon_url: url },
        { connector_id: 'mail', display_name: 'Mail', icon_url: dataUrl },
        { connector_id: sdkId, display_name: 'SDK', icon_url: dataUrl },
        { connector_id: 'calendar', display_name: 'Calendar', icon_url: '' }
      ].map((connector) => ({ ...connector, direct_only: false, exposure: { revision: 3, default_mode: 'deferred' } })),
      capabilities: [{ connector_id: 'reports', capability_kind: 'tool', capability_key: 'read', display_name: 'Read reports', description: 'Read all' }]
    }));

    const targets = await apiFromFetch(fetch).groupPermissions.listAssignableTargets();

    expect(targets.map(({ id, iconUrl }) => [id, iconUrl])).toEqual([
      ['reports', url],
      ['mail', dataUrl],
      [sdkId, dataUrl],
      ['calendar', '']
    ]);
    expect(targets[0]?.exposure).toEqual({ revision: 3, default_mode: 'deferred' });
    expect(targets[0]?.capabilities).toEqual([{ kind: 'tool', key: 'read', label: 'Read reports', description: 'Read all' }]);
    expect(fetch).toHaveBeenCalledExactlyOnceWith(
      '/api/admin/permissions/assignable-targets', expect.objectContaining({ method: 'GET' })
    );
  });

  test.each([
    { default_mode: 'direct', revision: 1, groups: {} },
    { revision: 1, policy: { mode: 'direct', groups: {} } }
  ])('rejects inventory exposure containing policies: %j', async (exposure): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({
      connectors: [{ connector_id: 'mail', display_name: 'Mail', icon_url: '', direct_only: true, exposure }],
      capabilities: []
    }));
    await expect(apiFromFetch(fetch).groupPermissions.listAssignableTargets()).rejects.toMatchObject({ direction: 'inbound' });
  });

  test('rejects external icons for managed assignment targets', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({
      connectors: [{
        connector_id: 'sdk:6a31e80e-b646-4cb5-9b32-d59dd6281d9b', display_name: 'SDK',
        icon_url: 'https://external.test/icon.svg', direct_only: false, exposure: { revision: 0, default_mode: 'direct' }
      }],
      capabilities: []
    }));
    await expect(apiFromFetch(fetch).groupPermissions.listAssignableTargets()).rejects.toThrow(SchemaValidationError);
  });
});

describe('partial group permission updates', () => {
  test('blocks a mixed wildcard addition before transport but permits cleanup alongside downstream grants', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(new Response(null, { status: 204 }));
    const api = apiFromFetch(fetch);
    const id = 'sdk:ffde2caa-90a0-4b14-a533-71eff5238487';
    const downstream = { connector_id: 'calendar', permission_status: 'enabled' } as const;
    const group = { target: { kind: 'group', target_id: 'a'.repeat(32) }, group_id: 'g1' };
    await expect(api.permissionTargets.patchGroupConnectors(group, {
      operation: 'patch_connectors', connectors: [downstream, { connector_id: id, permission_status: 'enabled' }], capabilities: []
    })).rejects.toMatchObject({ direction: 'outbound' });
    expect(fetch).not.toHaveBeenCalled();
    await expect(api.permissionTargets.patchGroupConnectors(group, {
      operation: 'patch_connectors', connectors: [downstream, { connector_id: id, permission_status: 'disabled' }], capabilities: []
    })).resolves.toBeUndefined();
  });
});
