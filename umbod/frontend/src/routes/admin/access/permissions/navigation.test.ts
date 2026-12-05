import { beforeEach, describe, expect, test, vi } from 'vitest';
import { GroupPermissionsRouteState } from '#lib/components/admin/group-permissions/group-permissions-route-state.svelte.js';
import { load as layoutLoad } from './+layout';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';

const groups = vi.hoisted(() => ({ list: vi.fn() }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: (): object => ({ groups }) }));

beforeEach(() => {
  vi.resetAllMocks();
  groups.list.mockResolvedValue([{ group_id: 'team', label: 'Team', description: '', revision: 1 }]);
});

describe('group permissions navigation', () => {
  test.each([['billing', 'list'], ['team/billing ?#', 'list items+details'], ['a'.repeat(200), 'b'.repeat(200)]])('parses deep links: %s', (connectorId, operationId): void => {
    const query = new URLSearchParams({ connector: connectorId, operation: operationId });
    const route = new GroupPermissionsRouteState(() => new URL('https://umbod.test/admin/access/permissions/connectors?' + query));
    expect(route.initialTarget).toEqual({ connectorId, operationId });
    expect(route.backHref).toBe('/admin/openapi-connectors/' + encodeURIComponent(connectorId));
  });

  test.each(['', '?connector=billing', '?operation=list', '?connector=&operation=list', '?connector=billing&operation=', '?connector=%00billing&operation=list', '?connector=billing&operation=list%0Aitems', '?connector=%7F&operation=list', '?connector=' + 'a'.repeat(201) + '&operation=list'])('ignores invalid targets: %s', (query): void => {
    const route = new GroupPermissionsRouteState(() => new URL('https://umbod.test/admin/access/permissions/connectors' + query));
    expect(route.initialTarget).toBeNull();
    expect(route.backHref).toBeNull();
  });

  test('does not load the catalogue when the administration guard denies access', async (): Promise<void> => {
    const denial = { status: 403 };
    await expect(layoutLoad({ fetch: vi.fn(), parent: vi.fn().mockRejectedValue(denial) } as never)).rejects.toBe(denial);
    expect(groups.list).not.toHaveBeenCalled();
  });

  test('loads only the shared catalogue in the persistent parent', async (): Promise<void> => {
    const result = await layoutLoad({ fetch: vi.fn(), parent: vi.fn() } as never);
    expect(result).toEqual({ permissionGroups: [{ group_id: 'team', label: 'Team', description: '', revision: 1 }] });
    expect(groups.list).toHaveBeenCalledOnce();
  });

  test.each([401, 403])('preserves rejected access status %s', async (status): Promise<void> => {
    groups.list.mockRejectedValue(new HttpError(status, 'Access denied', null));
    await expect(layoutLoad({ fetch: vi.fn(), parent: vi.fn() } as never)).rejects.toMatchObject({ status, body: { message: 'Access denied' } });
  });

  test.each([new AuthenticationRequiredError(), new Error('Unavailable')])('propagates catalogue failures without replay', async (cause): Promise<void> => {
    groups.list.mockRejectedValue(cause);
    await expect(layoutLoad({ fetch: vi.fn(), parent: vi.fn() } as never)).rejects.toBe(cause);
    expect(groups.list).toHaveBeenCalledOnce();
  });
});

describe('group permissions navigation without the filesystem', () => {
  test.each(['connectors', 'filesystem'])('resolves the %s address to the connectors tab', (tab): void => {
    const location = (): URL => new URL(`https://umbod.test/admin/access/permissions/${tab}?group=team&connector=billing&operation=list`);
    const route = new GroupPermissionsRouteState(location, () => false);
    expect(route.activeTab).toBe('connectors');
    expect(route.initialTarget).toEqual({ connectorId: 'billing', operationId: 'list' });
    expect(route.description).not.toMatch(/namespace|file/i);
  });

  test('keeps the filesystem tab when the setting is on or unspecified', (): void => {
    const location = (): URL => new URL('https://umbod.test/admin/access/permissions/filesystem');
    expect(new GroupPermissionsRouteState(location).activeTab).toBe('filesystem');
    expect(new GroupPermissionsRouteState(location, () => true).activeTab).toBe('filesystem');
  });
});
