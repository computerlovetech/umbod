import { expect, test, vi } from 'vitest';
import { tick } from 'svelte';
import type { GroupExposureView } from '#lib/admin/permission-targets.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { recipient } from './group-editor.test-support';
import { createWorkspace } from './workspace.test-support';

const filesystem: GroupExposureView['providers'][number] = {
  default_mode: 'deferred', mode: 'inherit', revision: 5,
  key: 'internal:filesystem', name: 'filesystem', display_name: 'Filesystem', modes: ['deferred', 'code_mode'], group_overrides: true
};

function hasDraft(): boolean {
  return [...document.querySelectorAll('button')].some((button) => button.textContent?.trim() === 'Discard');
}

function setup(beforeActivate?: (fixture: ReturnType<typeof createWorkspace>) => void): ReturnType<typeof createWorkspace> {
  const fixture = createWorkspace();
  let provider = filesystem;
  fixture.exposure.mockImplementation((group) => Promise.resolve({
    ...group, providers: [group.group_id === 'a' ? provider : { ...filesystem, mode: 'code_mode' }], overrides: []
  }));
  fixture.write.mockImplementation((_, { mode }) => {
    provider = { ...provider, mode, revision: provider.revision + 1 };
    return Promise.resolve();
  });
  fixture.assignable.mockResolvedValue([{
    id: 'reports', displayName: 'Reports', directOnly: false, iconUrl: 'data:image/png;base64,AAAA', exposure: { revision: 3, default_mode: 'direct' },
    capabilities: [{ kind: 'tool', key: 'read', label: 'Read', description: '' }]
  }, {
    id: 'sdk:ffde2caa-90a0-4b14-a533-71eff5238487', displayName: 'Uploads', iconUrl: '', directOnly: true, exposure: { revision: 1, default_mode: 'direct' },
    capabilities: [{ kind: 'tool', key: 'upload', label: 'Upload', description: '' }]
  }]);
  beforeActivate?.(fixture);
  fixture.render('tool-exposure');
  return fixture;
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
  const { targets } = setup();
  await vi.waitFor(() => expect(element('[aria-label="Tool exposure for Filesystem"]')).toBeTruthy());
  expect(element('[aria-label="Built-in tools"] .identity svg')).toBeTruthy();
  expect(element('[aria-label="Connector tools"] .identity img').getAttribute('src')).toBe('data:image/png;base64,AAAA');
  expect(element('[aria-label="Connector tools"] li:last-child .connector-icon').textContent?.trim()).toBe('UP');
  expect(document.body.textContent).not.toContain('Built-in defaults');
  expect(targets).not.toHaveBeenCalled();
});

test('saves only the selected group override and preserves the default and other groups', async (): Promise<void> => {
  const { confirm, write, save } = setup();
  await choose('Filesystem', 'code_mode');
  expect(document.body.textContent).not.toContain('Fixed');
  element('aside li:nth-child(2) button').click();
  expect(confirm).toHaveBeenCalledOnce();
  expect(element('.group-header h3').textContent).toBe('Operators');
  submit();
  await vi.waitFor(() => expect(hasDraft()).toBe(false));
  expect(write).toHaveBeenCalledExactlyOnceWith(recipient(), {
    provider_key: filesystem.key, expected_revision: 5, mode: 'code_mode'
  }, expect.any(AbortSignal));
  expect(save).not.toHaveBeenCalled();
  element('[aria-label="Use default for Filesystem"]').click();
  await tick();
  submit();
  expect(write).toHaveBeenLastCalledWith(recipient(), {
    provider_key: filesystem.key, expected_revision: 6, mode: 'inherit'
  }, expect.any(AbortSignal));
});

test('restricts provider choices and upload modes and discards edits when switching groups', async (): Promise<void> => {
  const { confirm, write, exposure } = setup();
  await open('Filesystem');
  expect(document.querySelector('[role="option"][id$="-direct"]')).toBeNull();
  element('[role="option"][id$="-code_mode"]').click();
  await open('Uploads');
  expect(element('[role="option"][id$="-inherit"]').textContent).toContain('Direct');
  expect(document.querySelectorAll('[role="option"]')).toHaveLength(2);
  expect(document.querySelector('[role="option"][id$="-deferred"]')).toBeNull();
  confirm.mockReturnValue(true);
  element('aside li:nth-child(2) button').click();
  expect(confirm).toHaveBeenCalledOnce();
  await vi.waitFor(() => expect(element('.group-header h3').textContent).toBe('Readers'));
  await vi.waitFor(() => expect(element('[aria-label="Tool exposure for Filesystem"]').textContent).toContain('Code Mode'));
  expect(exposure.mock.calls.map(([group]) => group.group_id)).toEqual(['a', 'b']);
  expect(hasDraft()).toBe(false);
  expect(write).not.toHaveBeenCalled();
});

test('keeps connector overrides editable without disclosing any built-ins', async (): Promise<void> => {
  const { save, write } = setup(({ exposure }): void => {
    exposure.mockResolvedValue({ ...recipient(), providers: [], overrides: [{ provider_key: 'connector:reports', mode: 'deferred' }] });
  });
  await vi.waitFor(() => expect(element('[aria-label="Use default for Reports"]')).toBeTruthy());
  expect(document.body.textContent).not.toContain('Built-in tools');
  element('[aria-label="Use default for Reports"]').click();
  await tick();
  submit();
  await vi.waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(write).not.toHaveBeenCalled();
});

test('connector overrides use the refreshed inventory revision after a 204', async (): Promise<void> => {
  const { assignable, exposure, save, write } = setup();
  await choose('Reports', 'deferred');
  assignable.mockResolvedValueOnce([{
    id: 'reports', displayName: 'Reports', iconUrl: '', directOnly: false, exposure: { revision: 7, default_mode: 'direct' },
    capabilities: [{ kind: 'tool', key: 'read', label: 'Read', description: '' }]
  }]);
  exposure.mockResolvedValueOnce({ ...recipient(), providers: [], overrides: [{ provider_key: 'connector:reports', mode: 'deferred' }] });
  submit();
  await vi.waitFor(() => expect(hasDraft()).toBe(false));
  element('[aria-label="Use default for Reports"]').click();
  await tick();
  submit();
  expect(save).toHaveBeenLastCalledWith(recipient(), {
    operation: 'patch_connectors', connectors: [], capabilities: [],
    exposures: [{ connector_id: 'reports', mode: 'inherit', expected_revision: 7 }]
  }, expect.any(AbortSignal));
  expect(write).not.toHaveBeenCalled();
});

test('a failed refresh acknowledges a saved mode and retry never replays the write', async (): Promise<void> => {
  const { write, exposure } = setup();
  await choose('Filesystem', 'code_mode');
  exposure.mockRejectedValueOnce(new Error('Unavailable'));
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Saved: Filesystem.'));
  expect(hasDraft()).toBe(false);
  const retry = [...document.querySelectorAll('button')].find((item) => item.textContent?.trim() === 'Retry');
  if (!retry) throw new Error('Retry unavailable');
  retry.click();
  await vi.waitFor(() => expect(element('[aria-label="Use default for Filesystem"]')).toBeTruthy());
  expect(write).toHaveBeenCalledOnce();
});

test('clears connector conflict feedback when retrying only the retained built-in edits', async (): Promise<void> => {
  const { save, write } = setup();
  save.mockRejectedValueOnce(new HttpError(409, 'Conflict', { detail: { code: 'tool_exposure_revision_conflict' } }));
  await choose('Reports', 'deferred');
  await choose('Filesystem', 'code_mode');
  submit();
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Changed elsewhere'));
  expect(write).not.toHaveBeenCalled();
  submit();
  await vi.waitFor(() => expect(hasDraft()).toBe(false));
  expect(save).toHaveBeenCalledOnce();
  expect(write).toHaveBeenCalledOnce();
  expect(document.querySelector('[role="alert"]')).toBeNull();
});

test('requires explicit reselection after a stale built-in patch', async (): Promise<void> => {
  const { exposure, write } = setup();
  await choose('Filesystem', 'code_mode');
  write.mockRejectedValueOnce(new HttpError(409, 'Conflict', { detail: { code: 'group_instance_changed' } }));
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Group identity changed'));
  expect(hasDraft()).toBe(false);
  expect(exposure).toHaveBeenCalledOnce();
  expect(document.querySelector('[aria-label="Tool exposure for Filesystem"]')).toBeNull();
});

test('discards built-in drafts when a connector save detects a replacement group', async (): Promise<void> => {
  const { save, write } = setup();
  save.mockRejectedValueOnce(new HttpError(409, 'Conflict', { detail: { code: 'group_instance_changed' } }));
  await choose('Reports', 'deferred');
  await choose('Filesystem', 'code_mode');
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Group identity changed'));
  expect(hasDraft()).toBe(false);
  expect([...document.querySelectorAll('button')].find((item) => item.textContent?.trim() === 'Save changes')?.disabled).toBe(true);
  expect(write).not.toHaveBeenCalled();
});

test('saves connectors without grants and reports a later built-in conflict without replaying writes', async (): Promise<void> => {
  const { write, save, exposure } = setup();
  write.mockRejectedValueOnce(new HttpError(409, 'Conflict', { detail: { code: 'tool_exposure_revision_conflict' } }));
  await choose('Reports', 'deferred');
  exposure.mockResolvedValueOnce({ ...recipient(), providers: [{ ...filesystem, default_mode: 'code_mode', revision: 8 }], overrides: [] });
  await choose('Filesystem', 'code_mode');
  submit();
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Saved: Connectors. Filesystem: Changed elsewhere'));
  expect(save).toHaveBeenCalledExactlyOnceWith(recipient(), { operation: 'patch_connectors',
    connectors: [], capabilities: [], exposures: [{ connector_id: 'reports', expected_revision: 3, mode: 'deferred' }]
  }, expect.any(AbortSignal));
  expect(write).toHaveBeenCalledOnce();
  expect(element('[aria-label="Tool exposure for Filesystem"]').textContent).toContain('Code Mode');
  expect(document.querySelector('[aria-label="Use default for Filesystem"]')).toBeNull();
  expect(hasDraft()).toBe(false);
});
