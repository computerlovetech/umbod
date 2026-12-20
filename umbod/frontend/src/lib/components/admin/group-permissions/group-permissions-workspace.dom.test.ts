import { InMemoryNamespaceAdministration } from '../../../../../tests/support/filesystem/in-memory-namespace-administration';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import { SvelteMap } from 'svelte/reactivity';
import type { ConnectorPermissionWriteResult } from '#lib/admin/group-permissions.js';
import type { GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import WorkspaceTestHarness from './WorkspaceTestHarness.test-support.svelte';
import { createWorkspace } from './workspace.test-support';

vi.mock('$app/state', () => ({ navigating: { to: null, from: null } }));
let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
});

const grantedAccessSelector = 'input[aria-label="Access to Reports"]';

const settle = async (): Promise<void> => { await tick(); await tick(); await tick(); };

describe('persistent group permissions composition', () => {
  it('replaces only active detail content and retains chrome, selection and connector drafts', async (): Promise<void> => {
    const fixture = createWorkspace();
    const { state } = fixture;
    const inputs = new SvelteMap<string, GroupPermissionsTab>([['tab', 'connectors']]);
    state.activate('connectors');
    await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
    component = mount(WorkspaceTestHarness, { target: document.body, props: { state, get tab(): GroupPermissionsTab { return inputs.get('tab')!; } } });
    flushSync();
    const selectors = ['.workspace-shell', '[aria-label="Administration navigation"]', 'section[aria-labelledby="group-permissions-title"] header', 'nav[aria-label="Group permission type"]', '.admin-split-workspace', 'aside[aria-label="Groups"]', '.groups', '.group-header'];
    const nodes = selectors.map((selector) => document.querySelector(selector));
    for (const node of nodes) expect(node).not.toBeNull();
    const editorLinks = (): string[] => [...document.querySelectorAll('nav[aria-label="Group permission type"] a')].map((link) => link.getAttribute('href') ?? '');
    expect(editorLinks()).toEqual(['/admin/access/permissions/connectors?group=a', '/admin/access/permissions/skills?group=a', '/admin/access/permissions/filesystem?group=a', '/admin/access/permissions/tool-exposure?group=a']);
    const grantedAccess = document.querySelector<HTMLInputElement>(grantedAccessSelector)!;
    grantedAccess.click();
    await settle();
    expect(state.connectors?.hasUnsavedChanges).toBe(true);
    state.activate('filesystem');
    inputs.set('tab', 'filesystem');
    await vi.waitFor(() => expect(document.body.textContent).toContain('Shared namespaces'));
    expect(grantedAccess.isConnected).toBe(false);
    state.activate('skills');
    inputs.set('tab', 'skills');
    await vi.waitFor(() => expect(document.body.textContent).toContain('No published skills.'));
    selectors.forEach((selector, index) => expect(document.querySelector(selector)).toBe(nodes[index]));
    state.activate('connectors');
    inputs.set('tab', 'connectors');
    await settle();
    expect(document.querySelector<HTMLInputElement>(grantedAccessSelector)?.checked).toBe(true);
    selectors.forEach((selector, index) => expect(document.querySelector(selector)).toBe(nodes[index]));
    const readers = [...document.querySelectorAll<HTMLButtonElement>('aside[aria-label="Groups"] button')].find((button) => button.textContent?.includes('Readers'))!;
    readers.click();
    await settle();
    expect(document.body.textContent).toContain('unsaved permission changes');
    const discard = [...document.querySelectorAll<HTMLButtonElement>('button')].find((button) => button.textContent === 'Discard changes')!;
    discard.click();
    await settle();
    expect(document.querySelector('.group-header h3')?.textContent).toBe('Readers');
    expect(state.selectedGroupId).toBe('b');
    expect(editorLinks()).toEqual(['/admin/access/permissions/connectors?group=b', '/admin/access/permissions/skills?group=b', '/admin/access/permissions/filesystem?group=b', '/admin/access/permissions/tool-exposure?group=b']);
    state.activate('filesystem');
    inputs.set('tab', 'filesystem');
    await settle();
    expect(fixture.targets).toHaveBeenCalledTimes(1);
    state.dispose();
  });


  it('clears open skill details when the selected group changes', async (): Promise<void> => {
    const { state, listSkills } = createWorkspace();
    const skill = { source_id: '28e5381a-5e82-4caa-a404-67139d683335', source_label: 'Team skills', name: 'review', description: 'Review code.' };
    listSkills.mockResolvedValueOnce({ group_id: 'a', groupInstance: null, items: [{ ...skill, granted: true }] });
    listSkills.mockResolvedValueOnce({ group_id: 'b', groupInstance: null, items: [{ ...skill, granted: false }] });
    try {
      state.activate('skills', 'a');
      component = mount(WorkspaceTestHarness, { target: document.body, props: { state, tab: 'skills' } });
      const disclosure = (): HTMLButtonElement | null => document.querySelector('button[aria-label="Skills for Team skills"]');
      await vi.waitFor(() => expect(disclosure()?.getAttribute('aria-expanded')).toBe('false'));
      const openSkills = disclosure();
      if (!openSkills) throw new Error('Missing Skills disclosure');
      flushSync(() => openSkills.click());
      expect(document.body.textContent).toContain('Review code.');
      const readers = [...document.querySelectorAll<HTMLButtonElement>('aside[aria-label="Groups"] button')].find((button) => button.textContent?.includes('Readers'));
      if (!readers) throw new Error('Missing Readers group');
      flushSync(() => readers.click());
      expect(document.body.textContent).not.toContain('Review code.');
      await vi.waitFor(() => expect(disclosure()?.getAttribute('aria-expanded')).toBe('false'));
      expect(document.body.textContent).toContain('0 / 1 stored grants');
    } finally {
      state.dispose();
    }
  });

  it('retains local namespace access across tab remounts and guards hidden drafts through the real sidebar', async (): Promise<void> => {
    const api = new InMemoryNamespaceAdministration([], ['a', 'b']);
    await api.create({ name: 'Research', groups: [] });
    const { state } = createWorkspace(undefined, api);
    const inputs = new SvelteMap<string, GroupPermissionsTab>([['tab', 'filesystem']]);
    await state.namespaces.ensureLoaded();
    state.activate('filesystem');
    component = mount(WorkspaceTestHarness, { target: document.body, props: { state, get tab(): GroupPermissionsTab { return inputs.get('tab')!; } } });
    await settle();
    const sidebar = document.querySelector('aside[aria-label="Groups"]');
    expect(sidebar).not.toBeNull();
    const read = document.querySelector<HTMLInputElement>('fieldset[aria-label="Access to Research"] input[value="read"]');
    expect(read).not.toBeNull();
    read!.click();
    await settle();
    expect((await api.list())[0].groups).toEqual([]);
    state.activate('connectors');
    inputs.set('tab', 'connectors');
    await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
    await settle();
    const readers = [...document.querySelectorAll<HTMLButtonElement>('aside[aria-label="Groups"] button')].find((button) => button.textContent?.includes('Readers'));
    expect(readers).toBeDefined();
    readers!.click();
    await settle();
    expect(document.body.textContent).toContain('unsaved permission changes');
    const cancel = [...document.querySelectorAll<HTMLButtonElement>('button')].find((button) => button.textContent?.trim() === 'Cancel');
    expect(cancel).toBeDefined();
    cancel!.click();
    await settle();
    expect(document.querySelector('.group-header h3')?.textContent).toBe('Operators');
    state.activate('filesystem');
    inputs.set('tab', 'filesystem');
    await settle();
    expect(document.querySelector<HTMLInputElement>('fieldset[aria-label="Access to Research"] input[value="read"]')?.checked).toBe(true);
    expect(document.querySelector<HTMLButtonElement>('button[aria-label="Save permissions"]')?.disabled).toBe(false);
    readers!.click();
    await settle();
    const discard = [...document.querySelectorAll<HTMLButtonElement>('button')].find((button) => button.textContent?.trim() === 'Discard changes');
    expect(discard).toBeDefined();
    discard!.click();
    await settle();
    expect(document.querySelector('.group-header h3')?.textContent).toBe('Readers');
    expect(document.querySelector<HTMLInputElement>('fieldset[aria-label="Access to Research"] input[value="none"]')?.checked).toBe(true);
    expect(document.querySelector<HTMLButtonElement>('button[aria-label="Save permissions"]')?.disabled).toBe(true);
    expect(document.querySelector('aside[aria-label="Groups"]')).toBe(sidebar);
    expect((await api.list())[0].groups).toEqual([]);
    state.dispose();
  });

  it('reconciles a save after its form unmounts on a tab change', async (): Promise<void> => {
    let complete!: (value: ConnectorPermissionWriteResult) => void;
    const save = vi.fn((): Promise<ConnectorPermissionWriteResult> => new Promise((resolve) => { complete = resolve; }));
    const { state, detail } = createWorkspace({ save });
    const inputs = new SvelteMap<string, GroupPermissionsTab>([['tab', 'connectors']]);
    state.activate('connectors');
    await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
    component = mount(WorkspaceTestHarness, { target: document.body, props: { state, get tab(): GroupPermissionsTab { return inputs.get('tab')!; } } });
    flushSync();
    document.querySelector<HTMLInputElement>(grantedAccessSelector)!.click();
    await settle();
    document.querySelector<HTMLButtonElement>('button[aria-label="Save permissions"]')!.click();
    await settle();
    expect(save).toHaveBeenCalledTimes(1);
    state.activate('filesystem');
    inputs.set('tab', 'filesystem');
    await settle();
    detail.mockResolvedValueOnce({ groupId: 'a', groupInstance: 'instance-a', connectorIds: ['reports'], capabilities: [] });
    complete('saved');
    await settle();
    state.activate('connectors');
    inputs.set('tab', 'connectors');
    await settle();
    expect(state.connectors?.saving).toBe(false);
    expect(state.connectors?.hasUnsavedChanges).toBe(false);
    expect(document.querySelector<HTMLInputElement>(grantedAccessSelector)?.checked).toBe(true);
    expect(document.querySelector<HTMLButtonElement>('button[aria-label="Save permissions"]')?.disabled).toBe(true);
    state.dispose();
  });
});
