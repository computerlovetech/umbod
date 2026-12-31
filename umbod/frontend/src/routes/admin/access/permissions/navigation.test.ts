import { beforeEach, describe, expect, test, vi } from 'vitest';
import { GroupPermissionsRouteState } from '#lib/components/admin/group-permissions/group-permissions-route-state.svelte.js';
import { catalogue, permissionPickers } from '#lib/components/admin/group-permissions/permission-catalogue.test-support.js';
import { agents, composePickers, presentations } from '#lib/components/admin/group-permissions/target-pickers.js';
import { load as loadPage } from './load-permissions.js';
import { load as layoutLoad } from './+layout';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';

const { groups, permissionTargets } = vi.hoisted(() => ({ groups: { list: vi.fn() }, permissionTargets: { catalogue: vi.fn() } }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: (): object => ({ groups, permissionTargets }) }));

beforeEach(() => {
  vi.resetAllMocks();
  permissionTargets.catalogue.mockResolvedValue(catalogue);
  groups.list.mockResolvedValue([{ group_id: 'team', instance_id: 'b'.repeat(32), label: 'Team', description: '', revision: 1 }]);
});

describe('group permissions navigation', () => {

  test.each(['connectors', 'skills', 'filesystem', 'tool-exposure'] as const)('keeps the active %s tab, query and fragment when changing groups', (tab): void => {
    const url = new URL(`https://umbod.test/admin/access/permissions/${tab}?group=old&other=a&other=b#details/[section]`);
    const route = new GroupPermissionsRouteState(() => url, () => permissionPickers);
    const next = new URL(route.selectionHref('A/B + C'), url);
    expect(next.pathname).toBe(url.pathname);
    expect(next.searchParams.get('group')).toBe('A/B + C');
    expect(next.searchParams.getAll('other')).toEqual(['a', 'b']);
    expect(next.hash).toBe(url.hash);
    expect(url.searchParams.get('group')).toBe('old');
  });

  test.each(['?agent=' + 'a'.repeat(32), '?group=team', '?agents'])('guards dirty and pending drafts on history or tab changes from %s', (query): void => {
    const url = new URL('/admin/access/permissions/skills' + query, 'https://umbod.test');
    const route = new GroupPermissionsRouteState(() => url, () => permissionPickers);
    const draft = { saving: false, dirty: true };
    for (const destination of ['connectors' + query, '?agent=' + 'b'.repeat(32), '?group=other', '/admin/connectors']) {
      const next = new URL(destination, url);
      expect(route.navigationDecision(draft, next.pathname, false, next)).toBe('confirm');
      expect(route.navigationDecision({ ...draft, saving: true }, next.pathname, false, next)).toBe('block');
    }
    expect(route.navigationDecision(draft, url.pathname, false, url)).toBe('allow');
  });

  test('keeps exact user identity on all eligible tabs and refuses unconfigured user selectors', (): void => {
    const id = '28e5381a5e824caaa40467139d683335';
    const url = new URL('https://umbod.test/admin/access/permissions/skills?users');
    const route = new GroupPermissionsRouteState(() => url, () => permissionPickers);
    expect(route.selectionHref(id)).toBe('/admin/access/permissions/skills?user=' + id);
    const picker = route.selection.picker;
    if (!picker) throw new Error('Missing user picker');
    expect(picker.tabs.map((tab) => picker.href(tab, id))).toEqual(
      ['connectors', 'skills', 'filesystem', 'tool-exposure'].map((tab) => '/admin/access/permissions/' + tab + '?user=' + id)
    );
    const missing = composePickers({ targets: catalogue.targets.filter(({ kind }) => kind !== 'user') }, presentations);
    for (const query of ['?users', '?user=' + id, '?group=team&users']) {
      expect(new GroupPermissionsRouteState(() => new URL(query, url), () => missing).selection.valid).toBe(false);
    }
  });

  test.each(['?users=x', '?user=', '?user=' + 'a'.repeat(32), '?users&agents', '?users&user=28e5381a5e824caaa40467139d683335',
    '?agents&agents', '?agent=', '?group=', '?group=%20', '?agents=x', '?agent=' + 'A'.repeat(32), '?agents&group=team',
    '?agent=' + 'a'.repeat(32) + '&group=team', '?agent=' + 'a'.repeat(32) + '&agent=' + 'b'.repeat(32)])('rejects invalid selection %s', (query): void => {
    const route = new GroupPermissionsRouteState(() => new URL(query, 'https://umbod.test/admin/access/permissions/skills'), () => permissionPickers);
    expect(route.selection.valid).toBe(false);
  });

  test.each(['connectors?users', 'skills?user=28e5381a5e824caaa40467139d683335', 'filesystem?agents', 'filesystem?agent=' + 'a'.repeat(32), 'skills?agent=' + 'a'.repeat(32), 'tool-exposure?agents', 'tool-exposure?agent=' + 'a'.repeat(32)])('does not fetch group data on a bookmarked %s link', async (path): Promise<void> => {
    const url = new URL('https://umbod.test/admin/access/permissions/' + path);
    await expect(loadPage({ url, fetch: vi.fn(), parent: vi.fn().mockResolvedValue({ permissionPickers }) })).resolves.toEqual({ permissionGroups: [] });
    expect(groups.list).not.toHaveBeenCalled();
  });

  test.each(['?agents', '?agent=' + 'a'.repeat(32), '?group=team&agents', '?group=team&service_test=' + 'a'.repeat(32),
    '?service_test=' + 'a'.repeat(32), '?group=%FF', '?unregistered=x'])('does not fall back to a group for the unavailable selection %s', async (query): Promise<void> => {
    permissionTargets.catalogue.mockResolvedValueOnce({ targets: catalogue.targets.filter(({ kind }) => kind !== 'agent') });
    const layout = await layoutLoad({ fetch: vi.fn(), parent: vi.fn() });
    const url = new URL('https://umbod.test/admin/access/permissions/connectors' + query);
    await expect(loadPage({ url, fetch: vi.fn(), parent: vi.fn().mockResolvedValue(layout) })).resolves.toEqual({ permissionGroups: [] });
    expect(groups.list).not.toHaveBeenCalled();
  });

  test('rejects duplicate picker kinds and conflicting URL selectors before navigation', (): void => {
    for (const extra of [agents, { ...agents, kind: 'service_test', emptyKey: 'group' }]) {
      expect(() => composePickers(catalogue, [...presentations, extra])).toThrow('Ambiguous permission picker keys');
    }
  });

  test('rejects duplicate group IDs before mounting an editor', async (): Promise<void> => {
    groups.list.mockResolvedValue(['Team', 'Other'].map((label) => ({ group_id: 'team', instance_id: 'b'.repeat(32), label, description: '', revision: 1 })));
    const url = new URL('https://umbod.test/admin/access/permissions/skills?group=team');
    await expect(loadPage({ url, fetch: vi.fn(), parent: vi.fn().mockResolvedValue({ permissionPickers }) }))
      .rejects.toMatchObject({ status: 502 });
  });

  test('does not load the catalogue when the administration guard denies access', async (): Promise<void> => {
    const denial = { status: 403 };
    await expect(layoutLoad({ fetch: vi.fn(), parent: vi.fn().mockRejectedValue(denial) })).rejects.toBe(denial);
    expect(permissionTargets.catalogue).not.toHaveBeenCalled();
    expect(groups.list).not.toHaveBeenCalled();
  });

  test('shares one catalogue across child loads and refreshes it for a new layout generation', async (): Promise<void> => {
    const fetch = vi.fn();
    const layout = await layoutLoad({ fetch, parent: vi.fn() });
    expect(groups.list).not.toHaveBeenCalled();
    const parent = vi.fn().mockResolvedValue(layout);
    const root = 'https://umbod.test/admin/access/permissions/';
    await loadPage({ url: new URL('skills?agents', root), fetch, parent });
    await loadPage({ url: new URL('filesystem?agents', root), fetch, parent });
    expect(groups.list).not.toHaveBeenCalled();
    const result = await loadPage({ url: new URL('connectors', root), fetch, parent });
    expect(permissionTargets.catalogue).toHaveBeenCalledOnce();
    await layoutLoad({ fetch, parent: vi.fn() });
    expect(permissionTargets.catalogue).toHaveBeenCalledTimes(2);
    expect(result).toEqual({ permissionGroups: [{ group_id: 'team', instance_id: 'b'.repeat(32), label: 'Team', description: '', revision: 1 }] });
    expect(groups.list).toHaveBeenCalledOnce();
  });

  test.each([401, 403])('preserves group directory rejection %s in the child page', async (status): Promise<void> => {
    groups.list.mockRejectedValue(new HttpError(status, 'Access denied', null));
    const url = new URL('https://umbod.test/admin/access/permissions/connectors');
    await expect(loadPage({ url, fetch: vi.fn(), parent: vi.fn().mockResolvedValue({ permissionPickers }) }))
      .rejects.toMatchObject({ status, body: { message: 'Access denied' } });
    expect(groups.list).toHaveBeenCalledOnce();
  });

  test.each([401, 403])('preserves rejected access status %s', async (status): Promise<void> => {
    permissionTargets.catalogue.mockRejectedValue(new HttpError(status, 'Access denied', null));
    await expect(layoutLoad({ fetch: vi.fn(), parent: vi.fn() })).rejects.toMatchObject({ status, body: { message: 'Access denied' } });
  });

  test.each([new AuthenticationRequiredError(), new Error('Unavailable')])('propagates catalogue failures without replay', async (cause): Promise<void> => {
    permissionTargets.catalogue.mockRejectedValue(cause);
    await expect(layoutLoad({ fetch: vi.fn(), parent: vi.fn() })).rejects.toBe(cause);
    expect(permissionTargets.catalogue).toHaveBeenCalledOnce();
    expect(groups.list).not.toHaveBeenCalled();
  });
});
