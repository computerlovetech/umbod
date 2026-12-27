import { afterEach, expect, test, vi } from 'vitest';
import { mount, tick, unmount } from 'svelte';
import { ToolExposureConflictError, ToolExposureRejectedError, type InternalProvider, type ToolExposureAdapter } from '#lib/admin/tool-exposure.js';
import { AuthenticationRequiredError } from '#lib/admin/infrastructure/transport.js';
import WorkspaceTestHarness from './WorkspaceTestHarness.test-support.svelte';
import { createWorkspace } from './workspace.test-support';

vi.mock('$app/state', () => ({ navigating: { to: null, from: null } }));

const filesystem: InternalProvider = {
  key: 'internal:filesystem', name: 'filesystem', display_name: 'Filesystem', modes: ['deferred', 'code_mode'], group_overrides: true
};

let cleanup: () => Promise<void>;

afterEach(async (): Promise<void> => {
  await cleanup();
  document.body.replaceChildren();
});

function setup(beforeActivate?: (fixture: ReturnType<typeof createWorkspace>) => void): ReturnType<typeof createWorkspace> & { write: ReturnType<typeof vi.fn<ToolExposureAdapter['save']>> } {
  const write = vi.fn<ToolExposureAdapter['save']>(({ policy }) => Promise.resolve({ revision: 6, policy }));
  const fixture = createWorkspace(undefined, undefined, {
    list: () => Promise.resolve([filesystem, { ...filesystem, group_overrides: false, name: 'fixed', key: 'internal:fixed', display_name: 'Fixed' }]),
    exposure: () => ({
      read: () => Promise.resolve({ revision: 5, policy: { mode: 'deferred', groups: { b: { mode: 'code_mode' } } } }), save: write
    })
  });
  fixture.targets.mockResolvedValue([{
    id: 'reports', displayName: 'Reports', description: '', iconUrl: 'data:image/png;base64,AAAA', exposure: { revision: 3, policy: { mode: 'direct', groups: {} } },
    capabilities: [{ kind: 'tool', key: 'read', label: 'Read', description: '' }]
  }, {
    id: 'sdk:ffde2caa-90a0-4b14-a533-71eff5238487', displayName: 'Uploads', description: '', directOnly: true, exposure: { revision: 1, policy: { mode: 'deferred', groups: {} } },
    capabilities: [{ kind: 'tool', key: 'upload', label: 'Upload', description: '' }]
  }]);
  beforeActivate?.(fixture);
  const { state } = fixture;
  state.activate('tool-exposure', 'a');
  const component = mount(WorkspaceTestHarness, { target: document.body, props: { state, tab: 'tool-exposure' } });
  cleanup = async (): Promise<void> => { state.dispose(); await unmount(component); };
  return { ...fixture, write };
}

function element(selector: string): HTMLElement {
  const node = document.querySelector<HTMLElement>(selector);
  if (!node) throw new Error(`Missing ${selector}`);
  return node;
}

async function open(name: string): Promise<void> {
  const selector = `[role="combobox"][aria-label="Tool exposure for ${name}"]`;
  await vi.waitFor(() => expect(element(selector)).toBeTruthy());
  element(selector).click();
  await tick();
}

async function choose(name: string, value: string): Promise<void> {
  await open(name);
  element(`[role="option"][id$="-${value}"]`).click();
  await tick();
}

function submit(): void {
  const save = [...document.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Save changes');
  if (!save || save.disabled) throw new Error('Save changes unavailable');
  save.click();
}

test('shows area icons, supplied connector images and initials without a default editor', async (): Promise<void> => {
  setup();
  await vi.waitFor(() => expect(element('[aria-label="Tool exposure for Filesystem"]')).toBeTruthy());
  expect(element('[aria-label="Built-in tools"] .identity svg')).toBeTruthy();
  expect(element('[aria-label="Connector tools"] .identity img').getAttribute('src')).toBe('data:image/png;base64,AAAA');
  expect(element('[aria-label="Connector tools"] li:last-child .connector-icon').textContent?.trim()).toBe('UP');
  expect(document.body.textContent).not.toContain('Built-in defaults');
});

test('saves only the selected group override and preserves the default and other groups', async (): Promise<void> => {
  const { state, write, save } = setup();
  await choose('Filesystem', 'code_mode');
  expect(document.body.textContent).not.toContain('Fixed');
  state.requestSelection('b');
  expect(state.pendingSelection).toBe('b');
  state.resolveSelection('cancel');
  submit();
  await vi.waitFor(() => expect(state.dirty).toBe(false));
  expect(write).toHaveBeenCalledExactlyOnceWith({ operation: 'set_tool_exposure', expected_revision: 5,
    policy: { mode: 'deferred', groups: { a: { mode: 'code_mode' }, b: { mode: 'code_mode' } } } }, expect.any(AbortSignal), 'instance-a');
  expect(save).not.toHaveBeenCalled();
  element('[aria-label="Use default for Filesystem"]').click();
  await tick();
  submit();
  expect(write).toHaveBeenLastCalledWith({ operation: 'set_tool_exposure', expected_revision: 6,
    policy: { mode: 'deferred', groups: { b: { mode: 'code_mode' } } } }, expect.any(AbortSignal), 'instance-a');
});

test('restricts provider choices and upload modes and discards edits when switching groups', async (): Promise<void> => {
  const { state, write } = setup();
  await open('Filesystem');
  expect(document.querySelector('[role="option"][id$="-direct"]')).toBeNull();
  element('[role="option"][id$="-code_mode"]').click();
  await open('Uploads');
  expect(element('[role="option"][id$="-inherit"]').textContent).toContain('Direct');
  expect(document.querySelectorAll('[role="option"]')).toHaveLength(2);
  expect(document.querySelector('[role="option"][id$="-deferred"]')).toBeNull();
  state.requestSelection('b');
  state.resolveSelection('discard');
  await vi.waitFor(() => expect(element('[aria-label="Tool exposure for Filesystem"]').textContent).toContain('Code Mode'));
  expect(state.selectedGroupId).toBe('b');
  expect(state.dirty).toBe(false);
  expect(write).not.toHaveBeenCalled();
});

test('keeps built-ins read-only until a failed group lookup is retried and verified', async (): Promise<void> => {
  const { state, detail, write } = setup(({ detail }): void => {
    detail.mockRejectedValueOnce(new AuthenticationRequiredError());
  });
  const control = (): HTMLElement => element('[aria-label="Tool exposure for Filesystem"]');
  await vi.waitFor(() => expect(control().matches(':disabled')).toBe(true));
  control().click();
  await tick();
  expect(document.querySelector('[role="listbox"]')).toBeNull();
  expect(state.dirty).toBe(false);
  detail.mockResolvedValueOnce({ groupId: 'a', groupInstance: 'new-a', connectorIds: [], capabilities: [] });
  const retry = [...document.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Retry');
  if (!retry) throw new Error('Retry unavailable');
  retry.click();
  await vi.waitFor(() => expect(control().matches(':disabled')).toBe(false));
  expect(state.dirty).toBe(false);
  await choose('Filesystem', 'code_mode');
  submit();
  await vi.waitFor(() => expect(state.dirty).toBe(false));
  expect(write).toHaveBeenCalledExactlyOnceWith(expect.anything(), expect.any(AbortSignal), 'new-a');
});

test('clears connector conflict feedback when retrying only the retained built-in edits', async (): Promise<void> => {
  const { state, save, write } = setup();
  save.mockResolvedValueOnce('tool_exposure_revision_conflict');
  await choose('Reports', 'deferred');
  await choose('Filesystem', 'code_mode');
  submit();
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Nothing saved'));
  expect(write).not.toHaveBeenCalled();
  submit();
  await vi.waitFor(() => expect(state.dirty).toBe(false));
  expect(save).toHaveBeenCalledOnce();
  expect(write).toHaveBeenCalledOnce();
  expect(document.querySelector('[role="alert"]')).toBeNull();
});

test('refreshes group identity if a built-in-only save detects a replacement', async (): Promise<void> => {
  const { state, detail, write } = setup();
  await choose('Filesystem', 'code_mode');
  detail.mockResolvedValueOnce({ groupId: 'a', groupInstance: 'new-a', connectorIds: [], capabilities: [] });
  write.mockRejectedValueOnce(new ToolExposureRejectedError('group_instance_changed'));
  submit();
  await vi.waitFor(() => expect(state.exposure?.connectors.groupInstance).toBe('new-a'));
  expect(state.dirty).toBe(false);
  expect(document.body.textContent).toContain('Group identity changed');
});

test('discards built-in drafts when a connector save detects a replacement group', async (): Promise<void> => {
  const { state, save, write } = setup();
  save.mockResolvedValueOnce('group_instance_changed');
  await choose('Reports', 'deferred');
  await choose('Filesystem', 'code_mode');
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Built-in changes were discarded'));
  expect(state.dirty).toBe(false);
  expect(state.exposure?.canSave).toBe(false);
  expect(write).not.toHaveBeenCalled();
});

test('saves connectors without grants and reports a later built-in conflict without replaying writes', async (): Promise<void> => {
  const { state, write, save } = setup();
  write.mockRejectedValueOnce(new ToolExposureConflictError({ revision: 8, policy: { mode: 'code_mode', groups: {} } }));
  await choose('Reports', 'deferred');
  await choose('Filesystem', 'code_mode');
  submit();
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Saved: Connectors. Filesystem: Changed elsewhere'));
  expect(save).toHaveBeenCalledExactlyOnceWith('a', 'instance-a', {
    connectors: [], capabilities: [], exposures: [{ connector_id: 'reports', expected_revision: 3, mode: 'deferred' }]
  });
  expect(write).toHaveBeenCalledOnce();
  expect(element('[aria-label="Tool exposure for Filesystem"]').textContent).toContain('Code Mode');
  expect(document.querySelector('[aria-label="Use default for Filesystem"]')).toBeNull();
  expect(state.dirty).toBe(false);
});
