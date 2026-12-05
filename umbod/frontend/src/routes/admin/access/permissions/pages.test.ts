import { render } from 'svelte/server';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import { createRawSnippet } from 'svelte';
import { Window } from 'happy-dom';
import { describe, expect, test, vi } from 'vitest';
import PermissionsLayout from './+layout.svelte';

const state = vi.hoisted(() => ({ page: { url: new URL('https://umbod.test/admin/access/permissions/connectors') } }));
vi.mock('$app/state', () => ({ page: state.page }));
vi.mock('$app/navigation', () => ({ afterNavigate: vi.fn() }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: (): object => ({ groups: {}, namespaces: {} }) }));

const groups = [
  { group_id: 'admin', label: 'Administrators', description: '', revision: 1 },
  { group_id: 'research / + team', label: 'Research team', description: '', revision: 1 }
];

function renderPermissions(tab: string, query: string, permissionGroups = groups, filesystemEnabled = true): Window['document'] {
  state.page.url = new URL(`https://umbod.test/admin/access/permissions/${tab}${query}`);
  const children = createRawSnippet(() => ({ render: (): string => '<p>Active permission editor</p>' }));
  const document = new Window().document;
  document.body.innerHTML = render(PermissionsLayout, { props: { data: { permissionGroups, accountIdentity: { kind: 'hidden' }, sessionPresentation: configuredWorkspaceSession, filesystemEnabled }, children } }).body;
  return document;
}

describe('persistent group permissions layout', () => {
  test.each(['connectors', 'filesystem'] as const)('restores the exact requested group on %s and links both editors to it', (activeTab): void => {
    const document = renderPermissions(activeTab, '?group=research%20%2F%20%2B%20team');
    expect(document.querySelector('.group-header h3')?.textContent).toBe('Research team');
    expect(document.querySelector('section[aria-labelledby="group-permissions-title"] h2#group-permissions-title')?.textContent).toBe('Permissions');
    const navigation = document.querySelector('nav[aria-label="Group permission type"]')!;
    expect([...navigation.querySelectorAll('a')].map((link) => ({
      label: link.textContent, href: link.getAttribute('href'), current: link.getAttribute('aria-current')
    }))).toEqual([
      { label: 'Connectors', href: '/admin/access/permissions/connectors?group=research%20%2F%20%2B%20team', current: activeTab === 'connectors' ? 'page' : null },
      { label: 'Filesystem', href: '/admin/access/permissions/filesystem?group=research%20%2F%20%2B%20team', current: activeTab === 'filesystem' ? 'page' : null }
    ]);
    expect(document.body.textContent).toContain('Active permission editor');
    expect(document.querySelector('section[aria-labelledby="group-permissions-title"] header .admin-lede')?.textContent).toBe('Choose a group to manage connector permissions and shared namespace access.');
    expect(document.querySelectorAll('aside[aria-label="Groups"]')).toHaveLength(1);
  });

  test.each(['', '?group=unknown'])('makes both links reflect the default group for %s', (query): void => {
    const document = renderPermissions('filesystem', query);
    expect(document.querySelector('.group-header h3')?.textContent).toBe('Administrators');
    expect([...document.querySelectorAll('nav a')].map((link) => link.getAttribute('href'))).toEqual([
      '/admin/access/permissions/connectors?group=admin', '/admin/access/permissions/filesystem?group=admin'
    ]);
  });

  test('keeps links usable without inventing a group against an empty catalogue', (): void => {
    const document = renderPermissions('filesystem', '?group=unknown', []);
    expect(document.querySelector('.group-header')).toBeNull();
    expect([...document.querySelectorAll('nav a')].map((link) => link.getAttribute('href'))).toEqual([
      '/admin/access/permissions/connectors', '/admin/access/permissions/filesystem'
    ]);
  });

  test('keeps validated targeting on the connector link and leaves the filesystem link group-only', (): void => {
    const document = renderPermissions('connectors', '?operation=read%20details&connector=billing%2Freports&group=admin');
    const backLink = document.querySelector('section[aria-labelledby="group-permissions-title"] a[href="/admin/openapi-connectors/billing%2Freports"]');
    const heading = document.getElementById('group-permissions-title');
    expect(backLink?.textContent).toContain('Back to OpenAPI connector');
    const following = document.defaultView!.Node.DOCUMENT_POSITION_FOLLOWING;
    expect(backLink && heading && (backLink.compareDocumentPosition(heading) & following)).toBe(following);
    expect([...document.querySelectorAll('nav a')].map((link) => link.getAttribute('href'))).toEqual([
      '/admin/access/permissions/connectors?group=admin&connector=billing%2Freports&operation=read%20details',
      '/admin/access/permissions/filesystem?group=admin'
    ]);
  });
});

describe('group permissions without the filesystem', () => {
  test.each(['connectors', 'filesystem'] as const)('offers only the connectors tab and keeps it current at the %s address', (tab): void => {
    const document = renderPermissions(tab, '?group=research%20%2F%20%2B%20team', groups, false);
    const navigation = document.querySelector('nav[aria-label="Group permission type"]')!;
    expect([...navigation.querySelectorAll('a')].map((link) => ({
      label: link.textContent, href: link.getAttribute('href'), current: link.getAttribute('aria-current')
    }))).toEqual([
      { label: 'Connectors', href: '/admin/access/permissions/connectors?group=research%20%2F%20%2B%20team', current: 'page' }
    ]);
    expect(document.querySelector('.group-header h3')?.textContent).toBe('Research team');
    expect(document.querySelector('a[href*="/permissions/filesystem"]')).toBeNull();
    expect(document.querySelector('section[aria-labelledby="group-permissions-title"] header .admin-lede')?.textContent).toBe('Choose a group to manage connector permissions.');
  });
});
