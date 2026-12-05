import { render } from 'svelte/server';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import { createRawSnippet } from 'svelte';
import { Window } from 'happy-dom';
import { expect, test, vi } from 'vitest';
import AccessLayout from './+layout.svelte';

const { page } = vi.hoisted(() => ({ page: { url: new URL('https://umbod.test/admin/access') } }));
vi.mock('$app/state', () => ({ page, navigating: { to: null, from: null } }));

test.each([
  ['/admin/access', 'Groups', 'page'],
  ['/admin/access/namespaces', 'Shared namespaces', 'page'],
  ['/admin/access/permissions/connectors?group=research', 'Permissions', 'page'],
  ['/admin/access/permissions/filesystem?group=research', 'Permissions', 'location'],
  ['/admin/access/agent-tokens', 'Agent tokens', 'page']
])('renders Access and marks the local section current at %s', (path, section, current): void => {
  page.url = new URL(path, 'https://umbod.test');
  const children = createRawSnippet(() => ({ render: (): string => '<p>Current section content</p>' }));
  const document = new Window().document;
  document.body.innerHTML = render(AccessLayout, { props: { data: { accountIdentity: { kind: 'hidden' }, sessionPresentation: configuredWorkspaceSession, filesystemEnabled: true }, params: {}, children } }).body;
  expect(document.querySelector('h1')?.textContent).toBe('Access');
  expect(document.body.textContent).toContain('Current section content');
  const local = document.querySelector('nav[aria-label="Access sections"]')!;
  expect([...local.querySelectorAll('a')].map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
    ['Groups', '/admin/access'],
    ['Shared namespaces', '/admin/access/namespaces'],
    ['Agent tokens', '/admin/access/agent-tokens'],
    ['Permissions', '/admin/access/permissions/connectors']
  ]);
  expect([...local.querySelectorAll('a[aria-current]')].map((link) => [link.textContent, link.getAttribute('aria-current')])).toEqual([[section, current]]);
});

test.each([
  ['/admin/access', 'Groups'],
  ['/admin/access/agent-tokens', 'Agent tokens'],
  ['/admin/access/permissions/connectors?group=research', 'Permissions']
])('omits Shared namespaces at %s when the filesystem is off', (path, section): void => {
  page.url = new URL(path, 'https://umbod.test');
  const children = createRawSnippet(() => ({ render: (): string => '<p>Current section content</p>' }));
  const document = new Window().document;
  document.body.innerHTML = render(AccessLayout, { props: { data: { accountIdentity: { kind: 'hidden' }, sessionPresentation: configuredWorkspaceSession, filesystemEnabled: false }, params: {}, children } }).body;
  const local = document.querySelector('nav[aria-label="Access sections"]')!;
  expect([...local.querySelectorAll('a')].map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
    ['Groups', '/admin/access'],
    ['Agent tokens', '/admin/access/agent-tokens'],
    ['Permissions', '/admin/access/permissions/connectors']
  ]);
  expect([...local.querySelectorAll('a[aria-current]')].map((link) => [link.textContent, link.getAttribute('aria-current')])).toEqual([[section, 'page']]);
  expect(document.body.textContent).not.toContain('Shared namespaces');
});
