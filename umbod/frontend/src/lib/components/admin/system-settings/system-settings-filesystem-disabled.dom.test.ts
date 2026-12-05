import type { beforeNavigate as registerBeforeNavigate } from '$app/navigation';
import { mount, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import type { FilesystemSettingsAdministration } from '#lib/admin/system-settings/filesystem-settings-port.js';
import { InMemoryAgentBehaviourApi } from '#lib/agent-behaviour/in-memory.test-support.js';
import { InMemoryIdentityDirectory } from '#lib/identity-directory/in-memory.test-support.js';
import SystemSettingsContent from './SystemSettingsContent.svelte';

const { beforeNavigate } = vi.hoisted(() => ({ beforeNavigate: vi.fn<typeof registerBeforeNavigate>() }));
vi.mock('$app/navigation', () => ({ beforeNavigate }));

const mappingsHref = '/admin/system-settings?section=provider-group-mappings';
let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  beforeNavigate.mockClear();
});

function mountSettings(search: string, filesystemSettings: FilesystemSettingsAdministration | null): void {
  component = mount(SystemSettingsContent, {
    target: document.body,
    props: {
      query: new URLSearchParams(search),
      filesystemSettings,
      portableConnectorSettings: { get: async () => ({ enabled: false }), update: async (body) => body },
      providerGroupMappings: { get: async () => ({ mappings: [], source: 'built_in_default' as const }), update: async () => ({ mappings: [], source: 'built_in_default' as const }) },
      groups: { list: async () => [] },
      groupDirectory: new InMemoryIdentityDirectory(),
      diagnosticsConfiguration: new InMemoryAgentBehaviourApi().configuration
    }
  });
}

function sectionTitles(): string[] {
  const sidebar = document.querySelector('aside[aria-label="Settings sections"]');
  if (!sidebar) throw new Error('Missing settings sections');
  return [...sidebar.querySelectorAll('a strong')].map((title): string => title.textContent ?? '');
}

test('without the filesystem the page lists no Filesystem section and opens on Group mappings', async (): Promise<void> => {
  mountSettings('', null);

  await vi.waitFor(() => expect(document.querySelector('section[aria-label="Group mapping settings"], [aria-label="Group mapping settings"]')).not.toBeNull());
  expect(sectionTitles()).toEqual(['Group mappings', 'Agent diagnostics', 'Portable connectors']);
  expect(document.querySelector(`a[href="${mappingsHref}"]`)?.getAttribute('aria-current')).toBe('location');
  expect(document.querySelector('a[href="/admin/system-settings"]')).toBeNull();
  expect(document.querySelector('h2')?.textContent).toBe('Group mappings');
  expect(document.body.textContent).not.toMatch(/Filesystem|file deletion/i);
  expect(document.querySelector('input[aria-label="Require approval for MCP file deletion"]')).toBeNull();
});

test('with the filesystem the page still opens on Filesystem and reads its settings once', async (): Promise<void> => {
  const get = vi.fn<FilesystemSettingsAdministration['get']>(async () => ({ require_mcp_file_deletion_approval: { value: true, source: 'built_in_default' as const } }));
  mountSettings('', { get, update: vi.fn() });

  await vi.waitFor(() => expect(document.querySelector('input[aria-label="Require approval for MCP file deletion"]')).not.toBeNull());
  expect(sectionTitles()).toEqual(['Filesystem', 'Group mappings', 'Agent diagnostics', 'Portable connectors']);
  expect(document.querySelector('a[href="/admin/system-settings"]')?.getAttribute('aria-current')).toBe('page');
  expect(get).toHaveBeenCalledOnce();
});
