import { createRawSnippet } from 'svelte';
import { render } from 'svelte/server';
import { Window } from 'happy-dom';
import { expect, test, vi } from 'vitest';
import { InMemoryPublicConfigurationProvider, publicConfigurationProvider } from '#lib/admin/infrastructure/public-configuration.js';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import { load as loadRoot } from '../../+layout';
import WorkspaceLayout from '../+layout.svelte';
import { load } from './+page';

const { page } = vi.hoisted(() => ({ page: { url: new URL('https://umbod.test/dashboard') } }));
vi.mock('$app/state', () => ({ page, navigating: { to: null, from: null } }));

async function rootData(filesystemEnabled?: boolean): ReturnType<typeof loadRoot> {
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp', filesystemEnabled });
  const readConfiguration = vi.spyOn(publicConfigurationProvider, 'get').mockImplementation(() => configuration.get());
  try {
    return await loadRoot();
  } finally {
    readConfiguration.mockRestore();
  }
}

function sidebarLinks(data: Awaited<ReturnType<typeof loadRoot>>): string[] {
  const children = createRawSnippet(() => ({ render: (): string => '<p>Workspace page</p>' }));
  const document = new Window().document;
  document.body.innerHTML = render(WorkspaceLayout, { props: { data, params: {}, children } }).body;
  const navigation = document.querySelector('nav[aria-label="Workspace navigation"]');
  if (!navigation) throw new Error('Missing workspace navigation');
  return [...navigation.querySelectorAll('a')].map((link): string => link.getAttribute('href') ?? '');
}

test('the Files route is not found when the deployment has no filesystem', async (): Promise<void> => {
  await expect(load({ parent: () => rootData(false) })).rejects.toMatchObject({ status: 404 });
});

test.each([undefined, true])('the Files route stays available when filesystemEnabled is %s', async (declared): Promise<void> => {
  await expect(load({ parent: () => rootData(declared) })).resolves.toBeUndefined();
});

test('the workspace sidebar has no Files item when the deployment has no filesystem', async (): Promise<void> => {
  const links = sidebarLinks(await rootData(false));
  expect(links).toContain('/dashboard');
  expect(links).toContain('/connectors');
  expect(links).not.toContain('/files');
});

test.each([undefined, true])('the workspace sidebar keeps Files when filesystemEnabled is %s', async (declared): Promise<void> => {
  expect(sidebarLinks(await rootData(declared))).toContain('/files');
  expect(sidebarLinks({ sessionPresentation: configuredWorkspaceSession, accountIdentity: { kind: 'hidden' } })).toContain('/files');
});
