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
    const route = new GroupPermissionsRouteState(() => new URL('https://umbod.test/admin/access/permissions/connectors?' + query.toString()));
    expect(route.initialTarget).toEqual({ connectorId, operationId });
    expect(route.backHref).toBe('/admin/openapi-connectors/' + encodeURIComponent(connectorId));
  });

  test.each(['', '?connector=billing', '?operation=list', '?connector=&operation=list', '?connector=billing&operation=', '?connector=%00billing&operation=list', '?connector=billing&operation=list%0Aitems', '?connector=%7F&operation=list', '?connector=' + 'a'.repeat(201) + '&operation=list'])('ignores invalid targets: %s', (query): void => {
    const route = new GroupPermissionsRouteState(() => new URL('https://umbod.test/admin/access/permissions/connectors' + query));
    expect(route.initialTarget).toBeNull();
    expect(route.backHref).toBeNull();
  });

  test.each(['connectors', 'skills', 'filesystem'] as const)('keeps the active %s tab, query and fragment when changing groups', (tab): void => {
    const url = new URL(`https://umbod.test/admin/access/permissions/${tab}?group=old&other=a&other=b#details/[section]`);
    const route = new GroupPermissionsRouteState(() => url);
    const next = new URL(route.groupHref('A/B + C'), url);
    expect(next.pathname).toBe(url.pathname);
    expect(next.searchParams.get('group')).toBe('A/B + C');
    expect(next.searchParams.getAll('other')).toEqual(['a', 'b']);
    expect(next.hash).toBe(url.hash);
    expect(url.searchParams.get('group')).toBe('old');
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
