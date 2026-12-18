import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import {
  ToolExposureConflictError, ToolExposureRejectedError, type Exposure, type ToolExposureAdapter
} from '#lib/admin/tool-exposure.js';
import ToolExposureEditor from './ToolExposureEditor.svelte';
import { ToolExposureSelection } from './tool-exposure-selection.svelte';

const api = vi.hoisted(() => ({
  capabilities: { get: vi.fn(), patch: vi.fn() },
  groups: { list: vi.fn() }
}));

vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: () => api }));

let component: ReturnType<typeof mount> | undefined;
afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  vi.resetAllMocks();
});

const direct: Exposure = { revision: 2, policy: { mode: 'direct', groups: {} } };

function show(initial: Exposure = direct) {
  const close = vi.fn<() => void>();
  const read = vi.fn<ToolExposureAdapter['read']>().mockResolvedValue(initial);
  const save = vi.fn<ToolExposureAdapter['save']>().mockImplementation(({ policy }) =>
    Promise.resolve({ revision: initial.revision + 1, policy }));
  const list = vi.fn().mockResolvedValue(['__proto__', 'constructor'].map((group_id) => ({
    group_id, label: group_id === '__proto__' ? 'Operations' : group_id, description: '', revision: 1
  })));
  component = mount(ToolExposureEditor, { target: document.body, props: { targetName: 'Filesystem', adapter: { read, save }, groups: { list }, close } });
  return { close, read, save, list };
}

function control(selector: string): HTMLInputElement {
  const element = document.querySelector<HTMLInputElement>(selector);
  if (!element) throw new Error('Missing ' + selector);
  return element;
}

function button(label: string): HTMLButtonElement {
  const element = [...document.querySelectorAll('button')].find((item) =>
    (item.getAttribute('aria-label') ?? item.textContent.trim()) === label);
  if (!element) throw new Error('Missing button ' + label);
  return element;
}

test('connector default edits and reset preserve all overrides from the loaded revision', async (): Promise<void> => {
  const selection = new ToolExposureSelection();
  const close = vi.fn<() => void>();
  const groups = { ['__proto__']: { mode: 'direct' }, team: { mode: 'code_mode' } } as const;
  const latest: Exposure = { revision: 6, policy: { mode: 'deferred', groups: { ...groups, newTeam: { mode: 'deferred' } } } };
  api.capabilities.get.mockResolvedValueOnce({ exposure: { revision: 2, policy: { mode: 'direct', groups } } })
    .mockResolvedValueOnce({ exposure: latest });
  api.capabilities.patch.mockRejectedValueOnce(new ToolExposureConflictError(latest))
    .mockResolvedValueOnce({ exposure: { revision: 7, policy: { mode: 'direct', groups: latest.policy.groups } } });
  selection.connector('native', 'calendar', 'Calendar', document.createElement('button'));
  if (!selection.editor) throw new Error('Missing connector editor');
  component = mount(ToolExposureEditor, { target: document.body, props: { ...selection.editor, close } });
  await afterPendingUpdates((): void => expect(control('[value="direct"]').checked).toBe(true));
  expect(document.querySelector('dialog h2')?.textContent).toBe('Default tool exposure · Calendar');
  expect(document.querySelector('dialog')?.textContent).not.toContain('Group overrides');
  expect(document.querySelectorAll('dialog input[type="radio"]')).toHaveLength(3);
  control('[value="code_mode"]').click();
  await tick();
  button('Save').click();
  await afterPendingUpdates((): void => expect(control('[role="alert"]').textContent).toContain('changed elsewhere'));
  expect(api.capabilities.patch.mock.calls[0][2]).toEqual({ operations: [{
    operation: 'set_tool_exposure', expected_revision: 2, policy: { mode: 'code_mode', groups }
  }] });
  expect(button('Save').disabled).toBe(true);
  button('Reload').click();
  await afterPendingUpdates((): void => expect(control('[value="deferred"]').checked).toBe(true));
  button('Reset default to Direct').click();
  await tick();
  button('Save').click();
  await afterPendingUpdates((): void => expect(close).toHaveBeenCalledOnce());
  expect(api.capabilities.patch.mock.calls[1][2]).toEqual({ operations: [{
    operation: 'set_tool_exposure', expected_revision: 6, policy: { mode: 'direct', groups: latest.policy.groups }
  }] });
  expect(api.groups.list).not.toHaveBeenCalled();
});

test('selects one exposure mode per scope for registered groups and commits once', async (): Promise<void> => {
  const { close, save } = show();
  await afterPendingUpdates((): void => expect(control('[value="direct"]').checked).toBe(true));
  expect([...document.querySelectorAll<HTMLInputElement>('dialog input[type="radio"]')].map((input) => input.value))
    .toEqual(['direct', 'deferred', 'code_mode']);
  expect(document.querySelector('dialog [role="switch"], dialog input[type="checkbox"]')).toBeNull();
  expect(document.querySelector('dialog h2')?.textContent).toBe('Tool exposure · Filesystem');
  expect(button('Save').disabled).toBe(true);
  control('[value="deferred"]').click();
  await tick();
  control('[role="combobox"]').click();
  await tick();
  control('[role="option"][id$="__proto__"]').click();
  await tick();
  expect(document.querySelector('dialog strong')?.textContent).toBe('Operations · __proto__');
  const group = '[aria-label="Mode for group __proto__"]';
  expect(control(group + ' [value="deferred"]').checked).toBe(true);
  control(group + ' [value="code_mode"]').click();
  await tick();
  expect(control(group + ' [value="deferred"]').checked).toBe(false);
  expect(control('[aria-label="Mode for default"] [value="deferred"]').checked).toBe(true);
  await tick();
  expect(save).not.toHaveBeenCalled();
  button('Save').click();
  button('Save').click();
  await afterPendingUpdates((): void => expect(close).toHaveBeenCalledOnce());
  expect(save).toHaveBeenCalledExactlyOnceWith({
    operation: 'set_tool_exposure', expected_revision: 2,
    policy: { mode: 'deferred', groups: { ['__proto__']: { mode: 'code_mode' } } }
  }, expect.any(AbortSignal));
  expect(Object.keys(save.mock.calls[0][0].policy.groups)).toEqual(['__proto__']);
});

test('removing an override and resetting defaults are drafts that Cancel discards', async (): Promise<void> => {
  const { close, save } = show({ revision: 1, policy: {
    mode: 'code_mode', groups: { constructor: { mode: 'deferred' as const } }
  } });
  await afterPendingUpdates((): void => expect(button('Remove override for constructor')).toBeDefined());
  button('Remove override for constructor').click();
  await tick();
  expect(document.querySelector('[aria-label="Mode for group constructor"]')).toBeNull();
  button('Reset to defaults').click();
  await tick();
  expect(control('[value="direct"]').checked).toBe(true);
  expect(control('[value="code_mode"]').checked).toBe(false);
  button('Cancel').click();
  expect(close).toHaveBeenCalledOnce();
  expect(save).not.toHaveBeenCalled();
});

test('blocks stale writes until reloading the current policy and registered groups', async (): Promise<void> => {
  const { save, read, list, close } = show();
  const next: Exposure = { revision: 5, policy: { mode: 'code_mode', groups: {} } };
  await afterPendingUpdates((): void => expect(control('[value="direct"]').checked).toBe(true));
  save.mockRejectedValueOnce(new ToolExposureConflictError(next));
  read.mockResolvedValueOnce(next);
  control('[value="deferred"]').click();
  await tick();
  button('Save').click();
  await afterPendingUpdates((): void => expect(control('[role="alert"]').textContent).toContain('changed elsewhere'));
  expect(button('Save').disabled).toBe(true);
  expect(close).not.toHaveBeenCalled();
  button('Reload').click();
  await afterPendingUpdates((): void => expect(control('[value="code_mode"]').checked).toBe(true));
  expect(list).toHaveBeenCalledTimes(2);
  button('Reset to defaults').click();
  await tick();
  button('Save').click();
  await afterPendingUpdates((): void => expect(close).toHaveBeenCalledOnce());
  expect(save.mock.calls[1][0]).toEqual({ operation: 'set_tool_exposure', expected_revision: 5, policy: direct.policy });
});

test('retains the draft and explains file upload restrictions when the provider requires Direct', async (): Promise<void> => {
  const { save, close } = show();
  save.mockRejectedValueOnce(new ToolExposureRejectedError('direct_tools_required'));
  await afterPendingUpdates((): void => expect(control('[value="direct"]').checked).toBe(true));
  control('[value="code_mode"]').click();
  await tick();
  button('Save').click();
  await afterPendingUpdates((): void => expect(control('[role="alert"]').textContent).toContain('Direct mode'));
  expect(control('[value="code_mode"]').checked).toBe(true);
  expect(close).not.toHaveBeenCalled();
});
