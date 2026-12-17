import { describe, expect, test, vi } from 'vitest';
import type { ConnectorPermissionWriteResult, GroupPermissionSnapshot, UpdateGroupPermissionsRequest } from '#lib/admin/group-permissions.js';
import { AuthenticationRequiredError } from '#lib/admin/infrastructure/transport.js';
import type { GroupPermissionsLoader } from './group-permissions-loader';
import type { GroupPermissionsSaver } from './group-permissions-saver';
import { GroupPermissionsState, type GroupPermissionsInitialData } from './group-permissions-state.svelte';

class ControllableSaver implements GroupPermissionsSaver {
  calls: Array<{ groupId: string; groupInstance: string; changes: UpdateGroupPermissionsRequest }> = [];
  complete!: (value: ConnectorPermissionWriteResult) => void;
  reject!: (reason: Error) => void;

  save(groupId: string, groupInstance: string, changes: UpdateGroupPermissionsRequest): Promise<ConnectorPermissionWriteResult> {
    this.calls.push({ groupId, groupInstance, changes });
    return new Promise((resolve, reject) => { this.complete = resolve; this.reject = reject; });
  }
}

const initialData = (): GroupPermissionsInitialData => ({
  groups: ['a', 'b'].map((groupId) => ({ groupId, label: groupId, description: '', revision: 1 })),
  preloadedGroup: { groupId: 'a', groupInstance: 'instance-a', connectorIds: [], capabilities: [] },
  assignableTargets: [{ id: 'target', displayName: 'Target', description: '', capabilities: [{ kind: 'tool', key: 'operation', label: 'Operation', description: '' }] }],
  exactMatchGuidance: ''
});

const createLoader = () => ({
  loadGroup: vi.fn(async (groupId: string): Promise<GroupPermissionSnapshot> => ({ groupId, groupInstance: `instance-${groupId}`, connectorIds: [], capabilities: [] })),
  loadConnectorSummaries: async (): Promise<[]> => [],
  loadAssignableTargets: vi.fn(async () => initialData().assignableTargets)
} satisfies GroupPermissionsLoader);

const setup = (): { state: GroupPermissionsState; saver: ControllableSaver; loader: ReturnType<typeof createLoader> } => {
  const saver = new ControllableSaver();
  const loader = createLoader();
  const state = new GroupPermissionsState(initialData(), 'Previous message', null, loader, saver);
  state.setConnectorPermission('target', true);
  return { state, saver, loader };
};

describe('state-owned connector permission saves', () => {
  test('saves only the selected group override with grants and reloads the connector revision', async (): Promise<void> => {
    const data = initialData();
    const [target] = data.assignableTargets;
    target.exposure = { revision: 3, policy: { mode: 'direct', groups: { b: { mode: 'code_mode' } } } };
    const saver = new ControllableSaver();
    const loader = createLoader();
    const state = new GroupPermissionsState(data, null, null, loader, saver);
    expect(state.exposureMode(target)).toBe('inherit');
    state.setExposure('target', 'deferred');
    expect(state.connectorIsGranted('target')).toBe(false);
    state.setCapabilityPermissions('target', target.capabilities, true);
    const pending = state.save();
    expect(saver.calls[0].changes).toEqual({
      connectors: [{ connector_id: 'target', permission_status: 'enabled' }],
      capabilities: [{ connector_id: 'target', capability_kind: 'tool', capability_key: 'operation', permission_status: 'enabled' }],
      exposures: [{ connector_id: 'target', mode: 'deferred', expected_revision: 3 }]
    });
    loader.loadAssignableTargets.mockResolvedValueOnce([{
      ...target, exposure: { revision: 4, policy: { mode: 'direct', groups: { a: { mode: 'deferred' }, b: { mode: 'code_mode' } } } }
    }]);
    saver.complete('saved');
    expect(await pending).toBe(true);
    expect(state.exposureMode(state.connectors[0])).toBe('deferred');
    state.setExposure('target', 'inherit');
    expect(state.canSave).toBe(true);
    expect(JSON.parse(state.selectedPermissionChangesJson)).toEqual({
      connectors: [], capabilities: [], exposures: [{ connector_id: 'target', mode: 'inherit', expected_revision: 4 }]
    });
    state.setExposure('target', 'deferred');
    expect(state.hasUnsavedChanges).toBe(false);
  });

  test('a stale mode refreshes exposure without dropping pending grants or silently retrying', async (): Promise<void> => {
    const data = initialData();
    const [target] = data.assignableTargets;
    target.exposure = { revision: 7, policy: { mode: 'direct', groups: {} } };
    const saver = new ControllableSaver();
    const loader = createLoader();
    const state = new GroupPermissionsState(data, null, null, loader, saver);
    state.setExposure('target', 'direct');
    state.setConnectorPermission('target', true);
    const pending = state.save();
    loader.loadAssignableTargets.mockResolvedValueOnce([{
      ...target, exposure: { revision: 8, policy: { mode: 'direct', groups: { a: { mode: 'code_mode' } } } }
    }]);
    saver.complete('tool_exposure_revision_conflict');
    expect(await pending).toBe(false);
    expect(state.exposureMode(state.connectors[0])).toBe('code_mode');
    expect(state.connectorIsGranted('target')).toBe(true);
    expect(state.saveMessage).toContain('Nothing saved');
    expect(saver.calls).toHaveLength(1);
    state.setExposure('target', 'inherit');
    expect(JSON.parse(state.selectedPermissionChangesJson)).toMatchObject({
      exposures: [{ connector_id: 'target', expected_revision: 8, mode: 'inherit' }]
    });
  });

  test('does not restage outdated grants when a conflicting save changed both grants and exposure', async (): Promise<void> => {
    const data = initialData();
    const [target] = data.assignableTargets;
    target.exposure = { revision: 1, policy: { mode: 'direct', groups: {} } };
    const saver = new ControllableSaver();
    const loader = createLoader();
    const state = new GroupPermissionsState(data, null, null, loader, saver);
    state.setExposure('target', 'code_mode');
    state.setCapabilityPermissions(target.id, target.capabilities, true);
    const pending = state.save();
    loader.loadGroup.mockResolvedValueOnce({
      groupId: 'a', groupInstance: 'instance-a', connectorIds: ['target'], capabilities: []
    });
    saver.complete('tool_exposure_revision_conflict');
    expect(await pending).toBe(false);
    expect(loader.loadGroup).toHaveBeenCalledOnce();
    expect(state.hasUnsavedChanges).toBe(false);
    expect(state.saveMessage).toContain('Permissions and tool exposure changed');
    expect(state.connectorIsGranted('target')).toBe(true);
    expect(state.grantedCapabilityCount('target')).toBe(0);
    expect(state.canSave).toBe(false);
  });

  test('completes without a mounted editor and reconciles canonical permissions in place', async (): Promise<void> => {
    const { state, saver, loader } = setup();
    state.toggleConnectorExpansion('target');
    const pending = state.save();
    expect(state.saving).toBe(true);
    expect(state.canSave).toBe(false);
    expect(state.saveMessage).toBeNull();
    expect(await state.save()).toBe(false);
    state.selectGroup('b');
    state.ensureSelection('b');
    state.setConnectorPermission('late', true);
    state.setCapabilityPermission({ connectorId: 'target', kind: 'tool', key: 'operation' }, true);
    state.discardSelectedDraft();
    expect(state.selectedGroupId).toBe('a');
    expect(state.selectedPermissionSet?.connectorIds).toEqual(['target']);
    expect(saver.calls).toEqual([{ groupId: 'a', groupInstance: 'instance-a', changes: { connectors: [{ connector_id: 'target', permission_status: 'enabled' }], capabilities: [] } }]);
    expect(loader.loadGroup).not.toHaveBeenCalled();
    const canonical = { groupId: 'a', connectorIds: ['canonical'], capabilities: [] };
    loader.loadGroup.mockResolvedValueOnce({ ...canonical, groupInstance: 'instance-a' });
    saver.complete('saved');
    expect(await pending).toBe(true);
    expect(state.saving).toBe(false);
    expect(state.selectedPermissionSet).toEqual(canonical);
    expect(state.groups.find((group) => group.groupId === 'a')).toEqual(canonical);
    expect(state.hasUnsavedChanges).toBe(false);
    expect(state.expandedConnectorId).toBe('target');
    expect(loader.loadGroup).toHaveBeenCalledExactlyOnceWith('a', expect.any(AbortSignal));
    state.selectGroup('b');
    await vi.waitFor(() => expect(state.editorStatus).toBe('ready'));
    state.selectGroup('a');
    await vi.waitFor(() => expect(state.editorStatus).toBe('ready'));
    expect(state.selectedPermissionSet).toEqual(canonical);
    expect(loader.loadGroup.mock.calls.map(([id]) => id)).toEqual(['a', 'b']);
  });

  test('reports a completed save when the session expires before refreshing', async (): Promise<void> => {
    const { state, saver, loader } = setup();
    const pending = state.save();
    loader.loadGroup.mockRejectedValueOnce(new AuthenticationRequiredError());
    saver.complete('saved');
    expect(await pending).toBe(false);
    expect(state.editorStatus).toBe('failed');
    expect(state.editorError).toBe('Permissions were saved. Sign in again to load permissions.');
    expect(state.hasUnsavedChanges).toBe(false);
    expect(saver.calls).toHaveLength(1);
  });

  test('rejections preserve the captured draft and permit retry', async (): Promise<void> => {
    const { state, saver } = setup();
    const draft = state.selectedPermissionSet;
    const pending = state.save();
    saver.reject(new Error('Unavailable'));
    expect(await pending).toBe(false);
    expect(state.selectedPermissionSet).toEqual(draft);
    expect(state.saveMessage).toContain('could not be saved');
    expect(state.canSave).toBe(true);
    const retry = state.save();
    expect(state.saveMessage).toBeNull();
    saver.complete('saved');
    expect(await retry).toBe(true);
    expect(saver.calls).toHaveLength(2);
  });

  test.each(['success', 'failure'] as const)('fences %s completion after disposal', async (outcome): Promise<void> => {
    const { state, saver } = setup();
    const pending = state.save();
    state.dispose();
    const snapshot = state.pageData;
    if (outcome === 'success') saver.complete('saved');
    else saver.reject(new Error('Obsolete'));
    expect(await pending).toBe(false);
    expect(state.pageData).toBe(snapshot);
    expect(state.saveMessage).toBeNull();
    expect(state.canSave).toBe(false);
    expect(await state.save()).toBe(false);
  });

  test.each(['saved', 'group_instance_changed'] as const)('discards the old draft if %s is followed by a different group instance', async (outcome): Promise<void> => {
    const { state, saver, loader } = setup();
    const pending = state.save();
    loader.loadGroup.mockResolvedValueOnce({ groupId: 'a', groupInstance: 'replacement-a', connectorIds: ['other'], capabilities: [] });
    saver.complete(outcome);
    expect(await pending).toBe(false);
    expect(saver.calls.map(({ groupInstance }) => groupInstance)).toEqual(['instance-a']);
    expect(loader.loadGroup).toHaveBeenCalledExactlyOnceWith('a', expect.any(AbortSignal));
    expect(state.selectedPermissionSet?.connectorIds).toEqual(['other']);
    expect(state.hasUnsavedChanges).toBe(false);
    expect(state.saveMessage).toContain('The group changed');
    expect(state.canSave).toBe(false);
    state.setConnectorPermission('target', true);
    const newSave = state.save();
    expect(saver.calls.map(({ groupInstance }) => groupInstance)).toEqual(['instance-a', 'replacement-a']);
    loader.loadGroup.mockResolvedValueOnce({ groupId: 'a', groupInstance: 'replacement-a', connectorIds: ['other', 'target'], capabilities: [] });
    saver.complete('saved');
    expect(await newSave).toBe(true);
  });

  test('never writes or fetches a replacement token to save a draft from a snapshot without an identity', async (): Promise<void> => {
    const saver = new ControllableSaver();
    const loader = createLoader();
    const state = new GroupPermissionsState({ ...initialData(), preloadedGroup: { groupId: 'a', connectorIds: [], capabilities: [] } }, null, 'a', loader, saver);
    state.setConnectorPermission('target', true);
    expect(state.hasUnsavedChanges).toBe(true);
    expect(state.canSave).toBe(false);
    expect(await state.save()).toBe(false);
    expect(state.saveMessage).toContain('Group identity is unavailable');
    expect(saver.calls).toEqual([]);
    expect(loader.loadGroup).not.toHaveBeenCalled();
  });

  test.each(['saved', 'group_instance_changed'] as const)('does not apply an obsolete %s result after selection changes', async (outcome): Promise<void> => {
    const { state, saver, loader } = setup();
    const pending = state.save();
    state.synchronizeServerData(initialData(), null, 'b');
    await vi.waitFor(() => expect(state.editorStatus).toBe('ready'));
    saver.complete(outcome);
    expect(await pending).toBe(false);
    expect(loader.loadGroup.mock.calls.map(([id]) => id)).toEqual(['b']);
    expect(state.selectedGroupId).toBe('b');
    expect(state.saveMessage).toBeNull();
    expect(state.hasUnsavedChanges).toBe(false);
  });

  test('does not submit clean, unselected or loading editors', async (): Promise<void> => {
    const saver = new ControllableSaver();
    const loader = createLoader();
    const state = new GroupPermissionsState(initialData(), null, null, loader, saver);
    expect(await state.save()).toBe(false);
    const empty = { ...initialData(), preloadedGroup: null };
    const unselected = new GroupPermissionsState(empty, null, null, loader, saver);
    expect(await unselected.save()).toBe(false);
    unselected.selectGroup('a');
    expect(await unselected.save()).toBe(false);
    expect(saver.calls).toEqual([]);
  });

  test('discards the selected draft without selecting or loading the pending group', (): void => {
    const { state, loader } = setup();
    state.selectGroup('b');
    expect(state.unsavedChangesWarning).not.toBeNull();
    state.discardSelectedDraft();
    expect(state.selectedGroupId).toBe('a');
    expect(state.hasUnsavedChanges).toBe(false);
    expect(state.unsavedChangesWarning).toBeNull();
    expect(state.pageData.pendingGroupId).toBeNull();
    expect(state.editorStatus).toBe('ready');
    expect(loader.loadGroup).not.toHaveBeenCalled();
  });

  test('ensures an active selection without restarting loading or clearing expansion', async (): Promise<void> => {
    const loader = createLoader();
    const state = new GroupPermissionsState({ ...initialData(), preloadedGroup: null }, null, 'a', loader);
    state.ensureSelection('a');
    state.ensureSelection('a');
    await vi.waitFor(() => expect(state.editorStatus).toBe('ready'));
    state.toggleConnectorExpansion('target');
    state.ensureSelection('a');
    expect(state.expandedConnectorId).toBe('target');
    expect(loader.loadGroup).toHaveBeenCalledTimes(1);
    expect(loader.loadAssignableTargets).toHaveBeenCalledTimes(1);
  });
});
