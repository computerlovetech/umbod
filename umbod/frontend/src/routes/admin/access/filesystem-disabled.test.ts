import { createRawSnippet } from 'svelte';
import { render } from 'svelte/server';
import { Window } from 'happy-dom';
import { describe, expect, test, vi } from 'vitest';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import AccessLayout from './+layout.svelte';
import { load as loadNamespaces } from './namespaces/+page';
import PermissionsLayout from './permissions/+layout.svelte';
import { load as loadFilesystemPermissions } from './permissions/filesystem/+page';

const { page, namespaces } = vi.hoisted(() => ({
  page: { url: new URL('https://umbod.test/admin/access') },
  namespaces: { list: vi.fn(), create: vi.fn(), update: vi.fn(), delete: vi.fn() }
}));
vi.mock('$app/state', () => ({ page, navigating: { to: null, from: null } }));
vi.mock('$app/navigation', () => ({ afterNavigate: vi.fn(), goto: vi.fn() }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: (): object => ({ groups: {}, namespaces }) }));

const rootData = { accountIdentity: { kind: 'hidden' as const }, sessionPresentation: configuredWorkspaceSession };
const groups = [{ group_id: 'research', label: 'Research team', description: '', revision: 1 }];
const content = createRawSnippet(() => ({ render: (): string => '<p>Section content</p>' }));

function renderAt(path: string, body: () => string): Window['document'] {
  page.url = new URL(path, 'https://umbod.test');
  const document = new Window().document;
  document.body.innerHTML = body();
  return document;
}

function links(document: Window['document'], label: string): (string | null)[][] {
  const navigation = document.querySelector(`nav[aria-label="${label}"]`);
  if (!navigation) throw new Error(`Missing navigation: ${label}`);
  return [...navigation.querySelectorAll('a')].map((link) => [link.textContent, link.getAttribute('href'), link.getAttribute('aria-current')]);
}

function permissions(path: string, filesystemEnabled?: boolean): Window['document'] {
  return renderAt(path, () => render(PermissionsLayout, { props: { data: { ...rootData, permissionGroups: groups, filesystemEnabled }, children: content } }).body);
}

describe('Access without the filesystem', () => {
  test('offers no Shared namespaces section', (): void => {
    const document = renderAt('/admin/access', () => render(AccessLayout, { props: { data: { ...rootData, filesystemEnabled: false }, params: {}, children: content } }).body);
    expect(links(document, 'Access sections')).toEqual([
      ['Groups', '/admin/access', 'page'],
      ['Agent tokens', '/admin/access/agent-tokens', null],
      ['Permissions', '/admin/access/permissions/connectors', null]
    ]);
  });

  test('the Shared namespaces route is not found', async (): Promise<void> => {
    await expect(loadNamespaces({ parent: async () => ({ ...rootData, filesystemEnabled: false }) })).rejects.toMatchObject({ status: 404 });
    await expect(loadNamespaces({ parent: async () => rootData })).resolves.toBeUndefined();
  });

  test('group permissions has no Filesystem tab and does not mention namespaces', (): void => {
    const document = permissions('/admin/access/permissions/connectors?group=research', false);
    expect(links(document, 'Group permission type')).toEqual([['Connectors', '/admin/access/permissions/connectors?group=research', 'page']]);
    expect(document.querySelector('.admin-lede')?.textContent).toBe('Choose a group to manage connector permissions.');
    expect(document.body.textContent).not.toMatch(/Filesystem|namespace/i);
  });

  test('treats the filesystem permissions URL as the connectors tab while the redirect is pending', (): void => {
    const document = permissions('/admin/access/permissions/filesystem?group=research', false);
    expect(links(document, 'Group permission type')).toEqual([['Connectors', '/admin/access/permissions/connectors?group=research', 'page']]);
  });

  test('opening the filesystem permissions URL lands on the connectors tab for the same group', async (): Promise<void> => {
    const url = new URL('https://umbod.test/admin/access/permissions/filesystem?group=research%20team');
    await expect(loadFilesystemPermissions({ url, parent: async () => ({ ...rootData, permissionGroups: groups, filesystemEnabled: false }) }))
      .rejects.toMatchObject({ status: 307, location: '/admin/access/permissions/connectors?group=research%20team' });
  });

  test('rendering the Access and permissions layouts sends no namespace request', (): void => {
    renderAt('/admin/access', () => render(AccessLayout, { props: { data: { ...rootData, filesystemEnabled: false }, params: {}, children: content } }).body);
    permissions('/admin/access/permissions/filesystem?group=research', false);
    for (const call of Object.values(namespaces)) expect(call).not.toHaveBeenCalled();
  });
});

describe('Access with the filesystem', () => {
  test.each([undefined, true])('keeps both permission tabs and the filesystem editor when filesystemEnabled is %s', async (declared): Promise<void> => {
    const document = permissions('/admin/access/permissions/filesystem?group=research', declared);
    expect(links(document, 'Group permission type')).toEqual([
      ['Connectors', '/admin/access/permissions/connectors?group=research', null],
      ['Filesystem', '/admin/access/permissions/filesystem?group=research', 'page']
    ]);
    const url = new URL('https://umbod.test/admin/access/permissions/filesystem?group=research');
    await expect(loadFilesystemPermissions({ url, parent: async () => ({ ...rootData, permissionGroups: groups, filesystemEnabled: declared }) })).resolves.toBeUndefined();
  });
});
