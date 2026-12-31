import { describe, expect, test } from 'vitest';
import type { GroupTargetGrants } from '#lib/admin/permission-targets.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import { GroupPermissionsState } from './group-permissions-state.svelte';
import { connectorDefaults, recipient, createLoader, type GroupEditorData } from './group-editor.test-support';

class ControllableSaver {
  calls: Parameters<GroupTargetGrants['patchGroupConnectors']>[] = [];
  complete!: () => void;
  reject!: (reason: Error) => void;

  patchGroupConnectors: GroupTargetGrants['patchGroupConnectors'] = (...args) => {
    this.calls.push(args);
    return new Promise<void>((resolve, reject) => { this.complete = resolve; this.reject = reject; });
  };
}

const initialData = (): GroupEditorData => ({
  snapshot: { groupId: 'a', groupInstance: 'instance-a', connectorIds: [], capabilities: [] },
  assignableTargets: [{ ...connectorDefaults, id: 'target', displayName: 'Target', capabilities: [{ kind: 'tool', key: 'operation', label: 'Operation', description: '' }] }],
});

type Fixture = { state: GroupPermissionsState; saver: ControllableSaver; loader: ReturnType<typeof createLoader> };

async function setup(data: GroupEditorData): Promise<Fixture> {
  const saver = new ControllableSaver();
  const loader = createLoader(data);
  const state = new GroupPermissionsState(recipient(data.snapshot.groupId), loader, saver);
  await afterPendingUpdates(() => expect(state.editorStatus).toBe('ready'));
  loader.loadGroup.mockClear();
  loader.loadConnectorInventory.mockClear();
  return { state, saver, loader };
}

async function withDraft(): Promise<Fixture> {
  const fixture = await setup(initialData());
  fixture.state.setConnectorPermission('target', true);
  return fixture;
}

describe('state-owned connector permission saves', () => {

  test('completes without a mounted editor and reconciles canonical permissions in place', async (): Promise<void> => {
    const { state, saver, loader } = await withDraft();
    state.toggleConnectorExpansion('target');
    const pending = state.save();
    expect(state.saving).toBe(true);
    expect(state.canSave).toBe(false);
    expect(state.saveMessage).toBeNull();
    expect(await state.save()).toBe(false);
    state.setConnectorPermission('late', true);
    state.setCapabilityPermission({ connectorId: 'target', kind: 'tool', key: 'operation' }, true);
    state.discardSelectedDraft();
    expect([...state.selectedConnectorIds]).toEqual(['target']);
    expect(saver.calls).toEqual([[recipient(), { operation: 'patch_connectors', connectors: [{ connector_id: 'target', permission_status: 'enabled' }], capabilities: [] }]]);
    expect(loader.loadGroup).not.toHaveBeenCalled();
    const canonical = { groupId: 'a', connectorIds: ['canonical'], capabilities: [] };
    loader.loadGroup.mockResolvedValueOnce({ ...canonical, groupInstance: 'instance-a' });
    saver.complete();
    expect(await pending).toBe(true);
    expect(state.saving).toBe(false);
    expect([...state.selectedConnectorIds]).toEqual(canonical.connectorIds);
    expect(state.hasUnsavedChanges).toBe(false);
    expect(state.expandedConnectorId).toBe('target');
    expect(loader.loadGroup).toHaveBeenCalledExactlyOnceWith(recipient(), expect.any(AbortSignal));
  });

  test('reports a completed save when the session expires before refreshing', async (): Promise<void> => {
    const { state, saver, loader } = await withDraft();
    const pending = state.save();
    loader.loadGroup.mockRejectedValueOnce(new AuthenticationRequiredError());
    saver.complete();
    expect(await pending).toBe(false);
    expect(state.editorStatus).toBe('failed');
    expect(state.editorError).toBe('Permissions were saved. Sign in again to load permissions.');
    expect(state.hasUnsavedChanges).toBe(false);
    expect(saver.calls).toHaveLength(1);
  });

  test('rejections preserve the captured draft and permit retry', async (): Promise<void> => {
    const { state, saver, loader } = await withDraft();
    const draft = state.selectedChanges;
    const pending = state.save();
    saver.reject(new Error('Unavailable'));
    expect(await pending).toBe(false);
    expect(state.selectedChanges).toEqual(draft);
    expect(loader.loadGroup).not.toHaveBeenCalled();
    expect(loader.loadConnectorInventory).not.toHaveBeenCalled();
    expect(state.saveMessage).toContain('could not be saved');
    expect(state.canSave).toBe(true);
    const retry = state.save();
    expect(state.saveMessage).toBeNull();
    saver.complete();
    expect(await retry).toBe(true);
    expect(saver.calls).toHaveLength(2);
    expect(loader.loadConnectorInventory).not.toHaveBeenCalled();
  });

  test.each(['saved', 'group_instance_changed', 'failure'] as const)('fences %s completion after disposal', async (outcome): Promise<void> => {
    const { state, saver, loader } = await withDraft();
    const pending = state.save();
    state.dispose();
    const snapshot = state.selectedChanges;
    if (outcome === 'failure') saver.reject(new Error('Obsolete'));
    else if (outcome === 'saved') saver.complete();
    else saver.reject(new HttpError(409, 'Conflict', { detail: { code: outcome } }));
    expect(await pending).toBe(false);
    expect(loader.loadGroup).not.toHaveBeenCalled();
    expect(state.selectedChanges).toEqual(snapshot);
    expect(state.saveMessage).toBeNull();
    expect(state.canSave).toBe(false);
    expect(await state.save()).toBe(false);
  });

  test('a stale group cannot refresh by name or submit a replacement draft', async (): Promise<void> => {
    const { state, saver, loader } = await withDraft();
    const pending = state.save();
    saver.reject(new HttpError(409, 'Conflict', { detail: { code: 'group_instance_changed' } }));
    expect(await pending).toBe(false);
    expect(state.editorError).toContain('Group identity changed');
    state.retrySelection();
    state.setConnectorPermission('target', true);
    expect(await state.save()).toBe(false);
    expect(state.hasUnsavedChanges).toBe(false);
    expect(loader.loadGroup).not.toHaveBeenCalled();
    expect(saver.calls).toHaveLength(1);
  });

  test('does not submit clean or loading editors', async (): Promise<void> => {
    const { state, loader, saver } = await setup(initialData());
    expect(await state.save()).toBe(false);
    const loading = new GroupPermissionsState(recipient(), loader, saver);
    expect(await loading.save()).toBe(false);
    expect(saver.calls).toEqual([]);
  });

  test('discards the selected draft without changing selection or reloading', async (): Promise<void> => {
    const { state, loader } = await withDraft();
    state.discardSelectedDraft();
    expect(state.hasUnsavedChanges).toBe(false);
    expect(state.editorStatus).toBe('ready');
    expect(loader.loadGroup).not.toHaveBeenCalled();
  });
});
