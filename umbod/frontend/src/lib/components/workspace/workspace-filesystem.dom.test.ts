import { afterEach, expect, test, vi } from 'vitest';
import { mount, unmount } from 'svelte';
import { workspaceApi } from '#lib/workspace/infrastructure/workspace-api.js';
import type { WorkspaceProfile } from '#lib/workspace/domain/profile.js';
import { WorkspaceRoute } from './workspace-route.test-support.svelte';
import WorkspaceRootHarness from './WorkspaceRootHarness.test-support.svelte';

vi.mock('$app/state', () => ({
  page: { url: new URL('https://umbod.test/dashboard'), error: null, status: 200, route: { id: '/(workspace)/dashboard' } },
  navigating: { to: null, from: null }
}));
vi.mock('$app/navigation', () => ({ beforeNavigate: vi.fn(), onNavigate: vi.fn(), afterNavigate: vi.fn() }));
vi.mock('#lib/workspace/infrastructure/workspace-api.js', () => ({ workspaceApi: vi.fn() }));
vi.mock('#lib/identity-directory/api.js', () => ({
  identityDirectoryApi: () => ({ observations: { observe: async (): Promise<void> => {} } })
}));

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function profile(administration: boolean): WorkspaceProfile {
  return {
    identity_key: 'account-one',
    user: { id: 'member', name: 'Member', email: 'member@example.test', picture: null },
    capabilities: { administration }
  };
}

async function sidebarLinks(filesystemEnabled: boolean | undefined, administration: boolean): Promise<(string | null)[]> {
  vi.mocked(workspaceApi).mockReturnValue({ profile: { get: async () => profile(administration) } });
  component = mount(WorkspaceRootHarness, { target: document.body, props: { route: new WorkspaceRoute(), filesystemEnabled } });
  await vi.waitFor(() => expect(document.querySelector('.account-name')?.textContent).toBe('Member'));
  await vi.waitFor(() => expect(Boolean(document.querySelector('nav[aria-label="Workspace navigation"] a[href="/admin/connectors"]'))).toBe(administration));
  return [...document.querySelectorAll('nav[aria-label="Workspace navigation"] a')].map((link) => link.getAttribute('href'));
}

test.each([false, true])('the workspace sidebar has no Files item when the filesystem is off: administration %s', async (administration: boolean): Promise<void> => {
  const request = vi.fn<typeof fetch>();
  vi.stubGlobal('fetch', request);
  const links = await sidebarLinks(false, administration);
  expect(links).not.toContain('/files');
  expect(links).toEqual(['/dashboard', '/connectors', '/insights/agent-behaviour', '/getting-started', ...(administration ? ['/admin/connectors'] : [])]);
  expect(document.querySelector('nav[aria-label="Workspace navigation"]')?.textContent).not.toContain('Files');
  expect(request).not.toHaveBeenCalled();
});

test.each([true, undefined])('the workspace sidebar keeps Files when the filesystem setting is %s', async (filesystemEnabled: boolean | undefined): Promise<void> => {
  expect(await sidebarLinks(filesystemEnabled, false)).toEqual(['/dashboard', '/connectors', '/files', '/insights/agent-behaviour', '/getting-started']);
});
