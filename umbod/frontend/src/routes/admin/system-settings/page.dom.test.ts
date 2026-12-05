import { mount, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import type { HeaderAccountIdentityState } from '#lib/header/accountIdentity.js';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import SystemSettingsPage from './+page.svelte';

const { filesystemSettings } = vi.hoisted(() => ({
  filesystemSettings: {
    get: vi.fn(async () => ({ require_mcp_file_deletion_approval: { value: true, source: 'built_in_default' as const } })),
    update: vi.fn()
  }
}));
vi.mock('$app/state', () => ({ page: { url: new URL('https://umbod.test/admin/system-settings') } }));
vi.mock('$app/navigation', () => ({ beforeNavigate: vi.fn() }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({
  adminApi: (): object => ({
    filesystemSettings,
    portableConnectorSettings: { get: async () => ({ enabled: false }), update: vi.fn() },
    providerGroupMappings: { get: async () => ({ mappings: [], source: 'built_in_default' }), update: vi.fn() },
    groups: { list: async () => [] }
  })
}));
vi.mock('#lib/identity-directory/api.js', () => ({ identityDirectoryApi: (): object => ({ groups: { search: async () => ({ groups: [] }) } }) }));
vi.mock('#lib/agent-behaviour/infrastructure/api.js', () => ({ agentBehaviourApi: (): object => ({ configuration: { get: vi.fn(), update: vi.fn() } }) }));

const accountIdentity: HeaderAccountIdentityState = { kind: 'visible', name: 'Administrator', email: 'admin@example.test', picture: null, hiddenValues: { id: 'administrator' } };
let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  filesystemSettings.get.mockClear();
});

function mountPage(filesystemEnabled?: boolean): void {
  component = mount(SystemSettingsPage, {
    target: document.body,
    props: { data: { accountIdentity, sessionPresentation: configuredWorkspaceSession, filesystemEnabled }, params: {} }
  });
}

function sectionTitles(): string[] {
  return [...document.querySelectorAll('aside[aria-label="Settings sections"] a strong')].map((title): string => title.textContent ?? '');
}

test('System settings never reads filesystem settings when the deployment has no filesystem', async (): Promise<void> => {
  mountPage(false);

  await vi.waitFor(() => expect(sectionTitles()).toContain('Group mappings'));
  expect(sectionTitles()).not.toContain('Filesystem');
  expect(document.querySelector('[aria-label="Group mapping settings"]')).not.toBeNull();
  expect(filesystemSettings.get).not.toHaveBeenCalled();
});

test.each([undefined, true])('System settings opens on Filesystem when filesystemEnabled is %s', async (declared): Promise<void> => {
  mountPage(declared);

  await vi.waitFor(() => expect(document.querySelector('input[aria-label="Require approval for MCP file deletion"]')).not.toBeNull());
  expect(sectionTitles()[0]).toBe('Filesystem');
  expect(filesystemSettings.get).toHaveBeenCalledOnce();
});
