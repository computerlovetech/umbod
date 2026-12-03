import { render } from 'svelte/server';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import { createRawSnippet } from 'svelte';
import { Window } from 'happy-dom';
import { expect, test, vi } from 'vitest';
import AccessLayout from './+layout.svelte';

const { page } = vi.hoisted(() => ({ page: { url: new URL('https://umbod.test/admin/access') } }));
vi.mock('$app/state', () => ({ page, navigating: { to: null, from: null } }));

test.each([
  ['/admin/access', 'Groups'],
  ['/admin/access/namespaces', 'Shared namespaces'],
  ['/admin/access/permissions/connectors?group=research', 'Permissions'],
  ['/admin/access/permissions/filesystem?group=research', 'Permissions'],
  ['/admin/access/agent-tokens', 'Agent tokens']
])('renders Access and marks the local section current at %s', (path, section): void => {
  page.url = new URL(path, 'https://umbod.test');
  const children = createRawSnippet(() => ({ render: (): string => '<p>Current section content</p>' }));
  const document = new Window().document;
  document.body.innerHTML = render(AccessLayout, { props: { data: { accountIdentity: { kind: 'hidden' }, sessionPresentation: configuredWorkspaceSession }, params: {}, children } }).body;
  expect(document.querySelector('h1')?.textContent).toBe('Access');
  expect(document.body.textContent).toContain('Current section content');
  const local = document.querySelector('nav[aria-label="Access sections"]')!;
  expect([...local.querySelectorAll('a')].map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
    ['Groups', '/admin/access'],
    ['Shared namespaces', '/admin/access/namespaces'],
    ['Agent tokens', '/admin/access/agent-tokens'],
    ['Permissions', '/admin/access/permissions/connectors']
  ]);
  expect([...local.querySelectorAll('a[aria-current="page"]')].map((link) => link.textContent)).toEqual([section]);
  const sidebar = document.querySelector('nav[aria-label="Administration navigation"]')!;
  expect([...sidebar.querySelectorAll('a[aria-current="page"]')].map((link) => link.getAttribute('href'))).toEqual(['/admin/access']);
});
