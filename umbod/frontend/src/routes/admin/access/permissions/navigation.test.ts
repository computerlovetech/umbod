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

  test.each(['connectors', 'skills', 'filesystem', 'tool-exposure'] as const)('keeps the active %s tab, query and fragment when changing groups', (tab): void => {
    const url = new URL(`https://umbod.test/admin/access/permissions/${tab}?group=old&other=a&other=b#details/[section]`);
    const route = new GroupPermissionsRouteState(() => url);
    const next = new URL(route.groupHref('A/B + C'), url);
    expect(next.pathname).toBe(url.pathname);
    expect(next.searchParams.get('group')).toBe('A/B + C');
    expect(next.searchParams.getAll('other')).toEqual(['a', 'b']);
    expect(next.hash).toBe(url.hash);
    expect(url.searchParams.get('group')).toBe('old');
  });

  test('blocks permission tab changes during exposure saves but preserves drafts between tabs otherwise', (): void => {
    const route = new GroupPermissionsRouteState(() => new URL('https://umbod.test/admin/access/permissions/tool-exposure'));
    const target = '/admin/access/permissions/skills';
    expect(route.navigationDecision({ saving: true, dirty: true }, target, false)).toBe('block');
    expect(route.navigationDecision({ saving: false, dirty: true }, target, false)).toBe('allow');
    expect(route.navigationDecision({ saving: false, dirty: true }, '/admin/connectors', false)).toBe('confirm');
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
