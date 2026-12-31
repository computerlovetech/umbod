import { render } from 'svelte/server';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import { createRawSnippet } from 'svelte';
import { Window } from 'happy-dom';
import { describe, expect, test, vi } from 'vitest';
import { permissionPickers } from '#lib/components/admin/group-permissions/permission-catalogue.test-support.js';
import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import PermissionsLayout from './+layout.svelte';

const state = vi.hoisted(() => ({ page: { data: { permissionGroups: Array<CatalogueGroup>() }, url: new URL('https://umbod.test/admin/access/permissions/connectors') } }));
vi.mock('$app/state', () => ({ page: state.page }));
vi.mock('$app/navigation', () => ({ afterNavigate: vi.fn(), beforeNavigate: vi.fn() }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: (): object => ({ groups: {}, permissionTargets: {} }) }));

const groups = [
  { group_id: 'admin', instance_id: 'a'.repeat(32), label: 'Administrators', description: '', revision: 1 },
  { group_id: 'research / + team', instance_id: 'b'.repeat(32), label: 'Research team', description: '', revision: 1 }
];

function renderPermissions(tab: string, query: string, permissionGroups = groups): Window['document'] {
  state.page.data.permissionGroups = permissionGroups;
  state.page.url = new URL(`https://umbod.test/admin/access/permissions/${tab}${query}`);
  const children = createRawSnippet(() => ({ render: (): string => '<p>Active permission editor</p>' }));
  const document = new Window().document;
  document.body.innerHTML = render(PermissionsLayout, { props: { data: { permissionPickers, accountIdentity: { kind: 'hidden' }, sessionPresentation: configuredWorkspaceSession }, children } }).body;
  return document;
}

describe('persistent group permissions layout', () => {
  test.each(['connectors', 'skills', 'filesystem', 'tool-exposure'] as const)('restores the exact requested group on %s and links each tab to it', (activeTab): void => {
    const document = renderPermissions(activeTab, '?group=research%20%2F%20%2B%20team');
    expect(document.querySelector('.group-header h3')?.textContent).toBe('Research team');
    expect(document.querySelector('section[aria-labelledby="group-permissions-title"] h2#group-permissions-title')?.textContent).toBe('Permissions');
    const navigation = document.querySelector('nav[aria-label="Group permission type"]')!;
    expect([...navigation.querySelectorAll('a')].map((link) => ({
      label: link.textContent, href: link.getAttribute('href'), current: link.getAttribute('aria-current')
    }))).toEqual([
      { label: 'Connectors', href: '/admin/access/permissions/connectors?group=research%20%2F%20%2B%20team', current: activeTab === 'connectors' ? 'page' : null },
      { label: 'Skills', href: '/admin/access/permissions/skills?group=research%20%2F%20%2B%20team', current: activeTab === 'skills' ? 'page' : null },
      { label: 'Filesystem', href: '/admin/access/permissions/filesystem?group=research%20%2F%20%2B%20team', current: activeTab === 'filesystem' ? 'page' : null },
      { label: 'Tool exposure', href: '/admin/access/permissions/tool-exposure?group=research%20%2F%20%2B%20team', current: activeTab === 'tool-exposure' ? 'page' : null }
    ]);
    expect(document.body.textContent).toContain('Active permission editor');
    expect(document.querySelector('section[aria-labelledby="group-permissions-title"] header .admin-lede')?.textContent).toBe('Choose a group to review permissions.');
    expect(document.querySelectorAll('aside[aria-label="Groups"]')).toHaveLength(1);
  });

  test('omits blank legacy IDs and links to the first selectable group by default', (): void => {
    const legacy = ['', ' '].map((group_id) => ({ group_id, instance_id: 'c'.repeat(32), label: 'Legacy group', description: '', revision: 1 }));
    const document = renderPermissions('filesystem', '', [...legacy, ...groups]);
    expect([...document.querySelectorAll('aside .group-name')].map((item) => item.textContent)).toEqual(['Administrators', 'Research team']);
    expect(document.querySelector('.group-header h3')?.textContent).toBe('Administrators');
    expect([...document.querySelectorAll('nav a')].map((link) => link.getAttribute('href'))).toEqual([
      '/admin/access/permissions/connectors?group=admin', '/admin/access/permissions/skills?group=admin', '/admin/access/permissions/filesystem?group=admin', '/admin/access/permissions/tool-exposure?group=admin'
    ]);
  });

  test.each([
    ['?agents', 'Agents'], ['?agent=missing', 'Agents'], ['?group=admin', 'Groups'], ['?users', 'Users']
  ])('keeps the target switch and shows search only for searchable directories on %s', (query, active): void => {
    const document = renderPermissions('connectors', query);
    const links = [...document.querySelectorAll('aside .modes a')];
    for (const heading of ['Groups', 'Agents', 'Users']) {
      expect(links.filter((link) => link.textContent === heading)).toHaveLength(1);
    }
    expect(links.filter((link) => link.getAttribute('aria-current') === 'true').map((link) => link.textContent)).toEqual([active]);
    if (active === 'Users') expect(document.querySelector('aside input')).not.toBeNull();
    else expect(document.querySelector('aside input')).toBeNull();
  });

  test.each(['?group=admin&agent=missing', '?agent=missing', '?group=unknown', '?group=admin&group=admin', '?user=missing', '?users&agents'])('never renders a fallback editor for %s', (query): void => {
    const document = renderPermissions('skills', query);
    expect(document.body.textContent).not.toContain('Active permission editor');
    expect(document.querySelector('[role=alert]')?.textContent).toContain('unavailable');
    expect(document.querySelector('.group-header')).toBeNull();
  });

  describe.each([
    ['Agent', '?agent=' + 'a'.repeat(32), '?agents'],
    ['User', '?user=28e5381a5e824caaa40467139d683335', '?users']
  ])('%s permission links', (kind, query, directory): void => {
    test.each([['connectors', 'Connectors'], ['skills', 'Skills'], ['filesystem', 'Filesystem'], ['tool-exposure', 'Tool exposure']])('preserves the exact selection and active %s category across links', (tab, label): void => {
      const document = renderPermissions(tab, query);
      const navigation = document.querySelector(`nav[aria-label="${kind} permission type"]`)!;
      expect([...navigation.querySelectorAll('a')].map((link) => link.getAttribute('href'))).toEqual([
        '/admin/access/permissions/connectors' + query, '/admin/access/permissions/skills' + query,
        '/admin/access/permissions/filesystem' + query, '/admin/access/permissions/tool-exposure' + query
      ]);
      expect(navigation.querySelector('[aria-current=page]')?.textContent).toBe(label);
      const path = '/admin/access/permissions/' + tab;
      expect(document.querySelector(`aside a[href="${path}"]`)?.textContent).toBe('Groups');
      expect(document.querySelector(`aside a[href="${path}${query}"][aria-current=true]`)?.textContent).toBe(kind + 's');
      if (kind === 'User') expect(document.querySelector('aside label')?.textContent).toBe('Search users');
      else expect(document.querySelector('aside input')).toBeNull();
      expect(document.body.textContent).not.toContain('Active permission editor');
      const group = renderPermissions(tab, '?group=admin');
      expect(group.querySelector(`aside a[href="${path}${directory}"]`)?.textContent).toBe(kind + 's');
    });
  });

  test('keeps links usable without inventing a group against an empty catalogue', (): void => {
    const document = renderPermissions('filesystem', '', []);
    expect(document.querySelector('.group-header')).toBeNull();
    expect([...document.querySelectorAll('nav a')].map((link) => link.getAttribute('href'))).toEqual([
      '/admin/access/permissions/connectors', '/admin/access/permissions/skills', '/admin/access/permissions/filesystem', '/admin/access/permissions/tool-exposure'
    ]);
  });
});
