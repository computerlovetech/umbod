import { expect, it, vi } from 'vitest';
import { flushSync, tick } from 'svelte';
import type { GroupPermissionSnapshot } from '#lib/admin/group-permissions.js';
import type { GroupSkillView } from '#lib/admin/permission-targets.js';
import { recipient } from './group-editor.test-support';
import { createWorkspace } from './workspace.test-support';

const reports = 'input[aria-label="Access to Reports"]';
const save = 'button[aria-label="Save permissions"]';
const readers = 'aside li:nth-child(2) button';
const read = 'fieldset[aria-label="Access to Research"] input[value="read"]';
const skill = { source_id: '28e5381a-5e82-4caa-a404-67139d683335', source_label: 'Team skills', name: 'review', description: 'Review code.' };

function control<T extends HTMLElement>(selector: string): T {
  const node = document.querySelector<T>(selector);
  if (!node) throw new Error('Missing ' + selector);
  return node;
}

function click(selector: string): void {
  flushSync(() => control(selector).click());
}

it('retains chrome across committed tabs, loading only the active editor and dropping confirmed drafts', async (): Promise<void> => {
  const { render, confirm, detail, targets, listSkills, namespaces, navigate } = createWorkspace();
  const list = namespaces;
  render('connectors', '');
  await vi.waitFor(() => expect(control(reports)).toBeTruthy());
  expect(listSkills).not.toHaveBeenCalled();
  expect(list).not.toHaveBeenCalled();
  const selectors = ['.workspace-shell', '[aria-label="Administration navigation"]', 'section[aria-labelledby="group-permissions-title"] header', 'nav[aria-label="Group permission type"]', '.admin-split-workspace', 'aside[aria-label="Groups"]', '.groups', '.group-header'];
  const nodes = selectors.map((selector) => document.querySelector(selector));
  for (const node of nodes) expect(node).not.toBeNull();
  const editorLinks = (): string[] => [...document.querySelectorAll('nav[aria-label="Group permission type"] a')].map((link) => link.getAttribute('href') ?? '');
  expect(editorLinks()).toEqual(['/admin/access/permissions/connectors?group=a', '/admin/access/permissions/skills?group=a', '/admin/access/permissions/filesystem?group=a', '/admin/access/permissions/tool-exposure?group=a']);
  const original = control<HTMLInputElement>(reports);
  click(reports);
  expect(navigate('filesystem?group=a')).toBe(false);
  expect(list).not.toHaveBeenCalled();
  expect(original.checked).toBe(true);
  confirm.mockReturnValue(true);
  expect(navigate('filesystem?group=a')).toBe(true);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Shared namespaces'));
  expect(original.isConnected).toBe(false);
  expect(list).toHaveBeenCalledOnce();
  expect(navigate('skills?group=a')).toBe(true);
  await vi.waitFor(() => expect(document.body.textContent).toContain('No published skills.'));
  expect(listSkills).toHaveBeenCalledExactlyOnceWith(recipient(), expect.any(AbortSignal));
  expect(detail).toHaveBeenCalledOnce();
  expect(navigate('connectors?group=a')).toBe(true);
  await vi.waitFor(() => expect(control<HTMLInputElement>(reports).checked).toBe(false));
  selectors.forEach((selector, index) => expect(document.querySelector(selector)).toBe(nodes[index]));
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(targets).toHaveBeenCalledTimes(2);
  click(readers);
  await vi.waitFor(() => expect(control('.group-header h3').textContent).toBe('Readers'));
  expect(editorLinks()).toEqual(['/admin/access/permissions/connectors?group=b', '/admin/access/permissions/skills?group=b', '/admin/access/permissions/filesystem?group=b', '/admin/access/permissions/tool-exposure?group=b']);
});

it('preserves a declined Skills draft and clears disclosure on a confirmed change', async (): Promise<void> => {
  const { render, listSkills, confirm } = createWorkspace();
  listSkills.mockImplementation((group) => Promise.resolve({ ...group, can_edit: true, items: [{ ...skill, granted: group.group_id === 'a' }] }));
  render('skills');
  const expand = 'button[aria-label="Skills for Team skills"]';
  await vi.waitFor(() => expect(control(expand).getAttribute('aria-expanded')).toBe('false'));
  click(expand);
  expect(document.body.textContent).toContain('Review code.');
  const grant = 'input[aria-label="Stored grant for review from Team skills"]';
  click(grant);
  click(readers);
  expect(control<HTMLInputElement>(grant).checked).toBe(false);
  expect(listSkills).toHaveBeenCalledOnce();
  confirm.mockReturnValue(true);
  click(readers);
  expect(document.body.textContent).not.toContain('Review code.');
  await vi.waitFor(() => expect(control(expand).getAttribute('aria-expanded')).toBe('false'));
  expect(document.body.textContent).toContain('0 / 1 stored grants');
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(listSkills.mock.calls.map(([group]) => group.group_id)).toEqual(['a', 'b']);
});

it.each(['account', 'group'])('aborts stale Skills reads after a committed %s change', async (change): Promise<void> => {
  const { render, listSkills, account } = createWorkspace();
  const late = Promise.withResolvers<GroupSkillView>();
  listSkills.mockReturnValueOnce(late.promise);
  render('skills');
  if (change === 'account') account('replacement');
  else click(readers);
  await vi.waitFor(() => expect(document.body.textContent).toContain('No published skills.'));
  expect(listSkills.mock.calls[0][1]?.aborted).toBe(true);
  expect(listSkills.mock.calls.map(([group]) => group.group_id)).toEqual(['a', change === 'group' ? 'b' : 'a']);
  late.resolve({ ...recipient(), can_edit: true, items: [{ ...skill, granted: true }] });
  await late.promise;
  await tick();
  expect(document.body.textContent).toContain('No published skills.');
});

it('keeps unsaved namespace access on cancellation and saves independently for the next group', async (): Promise<void> => {
  const { render, namespaces, patchNamespace, confirm } = createWorkspace();
  const entry = { namespace_id: crypto.randomUUID(), root_node_id: crypto.randomUUID(), name: 'Research', description: '', revision: 3 };
  namespaces.mockImplementation((group) => Promise.resolve({
    ...group, can_edit: true, nodes: [],
    namespaces: [{ ...entry, direct: group.group_id === 'a' ? 'read' : 'read_write' }]
  }));
  render('filesystem');
  await vi.waitFor(() => expect(control<HTMLInputElement>(read).checked).toBe(true));
  const sidebar = control('aside[aria-label="Groups"]');
  expect(control('[aria-label="Permission editor"]').querySelector('button[aria-label="Edit Research"], button[aria-label="Delete namespace: Research"]')).toBeNull();
  const none = 'fieldset[aria-label="Access to Research"] input[value="none"]';
  click(none);
  click(readers);
  expect(control('.group-header h3').textContent).toBe('Operators');
  expect(control<HTMLInputElement>(none).checked).toBe(true);
  expect(control<HTMLButtonElement>(save).disabled).toBe(false);
  confirm.mockReturnValue(true);
  click(readers);
  await vi.waitFor(() => expect(control<HTMLInputElement>('fieldset[aria-label="Access to Research"] input[value="read_write"]').checked).toBe(true));
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(control('.group-header h3').textContent).toBe('Readers');
  expect(control<HTMLButtonElement>(save).disabled).toBe(true);
  expect(patchNamespace).not.toHaveBeenCalled();
  namespaces.mockResolvedValueOnce({ ...recipient('b'), can_edit: true, nodes: [], namespaces: [{ ...entry, revision: 4, direct: 'none' }] });
  click(none);
  click(save);
  await vi.waitFor(() => expect(namespaces).toHaveBeenCalledTimes(3));
  expect(patchNamespace).toHaveBeenCalledExactlyOnceWith(recipient('b'), {
    operation: 'set_namespace_access', resource: { kind: 'filesystem_namespace', namespace_id: entry.namespace_id },
    access: 'none', expected_revision: 3
  }, expect.any(AbortSignal));
  expect(document.querySelector('dialog')).toBeNull();
  expect(control<HTMLInputElement>(none).checked).toBe(true);
  expect(control('aside[aria-label="Groups"]')).toBe(sidebar);
});

it('drops an unsaved connector draft on account replacement without a navigation prompt', async (): Promise<void> => {
  const { render, account, detail, confirm } = createWorkspace();
  render('connectors');
  await vi.waitFor(() => expect(control(reports)).toBeTruthy());
  click(reports);
  expect(control<HTMLButtonElement>(save).disabled).toBe(false);
  account('replacement');
  await vi.waitFor(() => expect(control<HTMLInputElement>(reports).checked).toBe(false));
  expect(control<HTMLButtonElement>(save).disabled).toBe(true);
  expect(detail.mock.calls.map(([group]) => group.group_id)).toEqual(['a', 'a']);
  expect(confirm).not.toHaveBeenCalled();
});

it.each(['account', 'removal'])('blocks tab and sidebar departure while saving and fences a late refresh after %s', async (replacement): Promise<void> => {
  const { render, save: write, confirm, navigate, account, detail, catalogue } = createWorkspace();
  const pending = Promise.withResolvers<void>();
  const refresh = Promise.withResolvers<GroupPermissionSnapshot>();
  write.mockReturnValueOnce(pending.promise);
  render('connectors');
  await vi.waitFor(() => expect(control(reports)).toBeTruthy());
  click(reports);
  click(save);
  expect(write).toHaveBeenCalledOnce();
  expect(navigate('filesystem?group=a')).toBe(false);
  expect(control<HTMLButtonElement>(readers).disabled).toBe(true);
  detail.mockReturnValueOnce(refresh.promise);
  pending.resolve();
  await vi.waitFor(() => expect(detail).toHaveBeenCalledTimes(2));
  expect(navigate('connectors?group=b')).toBe(false);
  expect(confirm).not.toHaveBeenCalled();
  if (replacement === 'account') account('replacement');
  else {
    catalogue([]);
    await tick();
    expect(control('[role=alert]').textContent).toContain('unavailable');
    expect(document.querySelector('form')).toBeNull();
    catalogue([{ group_id: 'a', instance_id: 'new-a', label: 'New operators', description: '', revision: 1 }]);
    await tick();
    expect(document.querySelector(reports)).toBeNull();
    click('aside li button');
  }
  await vi.waitFor(() => expect(control<HTMLInputElement>(reports).checked).toBe(false));
  expect(detail.mock.calls[1][1]?.aborted).toBe(true);
  refresh.resolve({ groupId: 'a', groupInstance: 'instance-a', connectorIds: ['reports'], capabilities: [] });
  await refresh.promise;
  await tick();
  expect(control<HTMLInputElement>(reports).checked).toBe(false);
  expect(control<HTMLButtonElement>(save).disabled).toBe(true);
  expect(detail.mock.calls.map(([group]) => group.group_id)).toEqual(['a', 'a', 'a']);
});

it('fences removed groups and only reloads when the selected registration returns', async (): Promise<void> => {
  const { render, catalogue, detail } = createWorkspace();
  const pending = Promise.withResolvers<GroupPermissionSnapshot>();
  detail.mockReturnValueOnce(pending.promise);
  render('connectors', '?group=b');
  expect(detail).toHaveBeenCalledExactlyOnceWith(recipient('b'), expect.any(AbortSignal));
  catalogue([]);
  await tick();
  expect(detail.mock.calls[0][1]?.aborted).toBe(true);
  pending.resolve({ groupId: 'b', groupInstance: 'old', connectorIds: ['reports'], capabilities: [] });
  await pending.promise;
  await tick();
  expect(control('[role=alert]').textContent).toContain('unavailable');
  expect(document.querySelector(reports)).toBeNull();
  const entry = { group_id: 'b', instance_id: 'new-b', label: 'New', revision: 2, description: '' };
  catalogue([entry]);
  await tick();
  expect(document.querySelector(reports)).toBeNull();
  click('aside li button');
  await vi.waitFor(() => expect(control<HTMLInputElement>(reports).checked).toBe(false));
  click(reports);
  const form = control('form');
  const input = control(reports);
  const submit = control(save);
  catalogue([{ ...entry, label: 'Renamed' }, { ...entry, group_id: 'c', instance_id: 'new-c', label: 'Added' }]);
  await tick();
  expect(control('.group-header h3').textContent).toBe('Renamed');
  expect(control('aside[aria-label="Groups"]').textContent).toContain('Added');
  expect(control('form')).toBe(form);
  expect(control(reports)).toBe(input);
  expect(control(save)).toBe(submit);
  expect(control<HTMLButtonElement>(save).disabled).toBe(false);
  expect(control<HTMLInputElement>(reports).checked).toBe(true);
  expect(detail).toHaveBeenCalledTimes(2);
});

it.each(['A / B+C', 'f'.repeat(32)])('edits the exact registered name %s through its distinct instance ID', async (group_id): Promise<void> => {
  const { render, catalogue, detail, save: write } = createWorkspace();
  const instance_id = 'e'.repeat(32);
  catalogue([{ group_id, instance_id, label: 'Operators', description: '', revision: 14 }]);
  render('connectors', '?group=' + encodeURIComponent(group_id));
  await vi.waitFor(() => expect(control(reports)).toBeTruthy());
  const selection = { group_id, target: { kind: 'group', target_id: instance_id } };
  expect(detail).toHaveBeenCalledExactlyOnceWith(selection, expect.any(AbortSignal));
  click(reports);
  click(save);
  await vi.waitFor(() => expect(detail).toHaveBeenCalledTimes(2));
  expect(write).toHaveBeenCalledExactlyOnceWith(selection, {
    operation: 'patch_connectors', connectors: [{ connector_id: 'reports', permission_status: 'enabled' }], capabilities: []
  });
});

it('selects only the first valid registered group when the URL has no target', async (): Promise<void> => {
  const { render, catalogue, detail, targets } = createWorkspace();
  catalogue(['', ' ', 'b', 'c'].map((group_id) => ({ group_id, instance_id: 'instance-' + group_id, label: group_id, description: '', revision: 1 })));
  render('connectors', '');
  await vi.waitFor(() => expect(control(reports)).toBeTruthy());
  expect(detail).toHaveBeenCalledExactlyOnceWith(recipient('b'), expect.any(AbortSignal));
  expect(targets).toHaveBeenCalledOnce();
  expect(document.querySelectorAll('.groups li')).toHaveLength(2);
});

it.each(['skills', 'connectors'] as const)('requests no %s data when no groups are registered', async (tab): Promise<void> => {
  const { render, catalogue, listSkills, targets, detail } = createWorkspace();
  catalogue([]);
  render(tab, '');
  await tick();
  expect(detail).not.toHaveBeenCalled();
  expect(targets).not.toHaveBeenCalled();
  expect(listSkills).not.toHaveBeenCalled();
  expect(document.querySelector('.group-header')).toBeNull();
  expect(document.body.textContent).toContain('No groups.');
  expect(document.querySelector('form')).toBeNull();
});
