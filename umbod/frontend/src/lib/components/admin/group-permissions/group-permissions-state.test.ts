import { describe, expect, test, vi } from 'vitest';
import type { ConnectorPermissionTarget, GroupPermissionSnapshot } from '#lib/admin/group-permissions.js';
import { BrowserRequestError } from '#lib/admin/infrastructure/browser-request.js';
import { GroupPermissionsState } from './group-permissions-state.svelte';
import { connectorDefaults, recipient, createLoader, loadedGroupEditor, type GroupEditorData } from './group-editor.test-support';

const targets = (id: string): ConnectorPermissionTarget[] => [{ ...connectorDefaults, id, displayName: id, capabilities: [] }];

const ready = async (state: GroupPermissionsState): Promise<void> => {
  await vi.waitFor(() => expect(state.editorStatus).toBe('ready'));
};

const unavailableGrantData = (): GroupEditorData => ({
  snapshot: {
    groupId: 'a',
    connectorIds: ['z-unavailable', 'available', 'other-unavailable'],
    capabilities: [
      { connectorId: 'z-unavailable', kind: 'tool', key: 'removed-tool' },
      { connectorId: 'z-unavailable', kind: 'prompt', key: 'removed-prompt' },
      { connectorId: 'capability-only', kind: 'resource', key: 'removed-resource' },
      { connectorId: 'available', kind: 'tool', key: 'retained-tool' },
      { connectorId: 'other-unavailable', kind: 'prompt', key: 'retained-prompt' }
    ]
  },
  assignableTargets: targets('available')
});

test('managed connector grants cannot be added or expanded and cleanup preserves individual grants', async (): Promise<void> => {
  const id = 'sdk:ffde2caa-90a0-4b14-a533-71eff5238487';
  const state = await loadedGroupEditor({
    snapshot: {
      groupId: 'team', connectorIds: [id],
      capabilities: [{ connectorId: id, kind: 'tool', key: 'read' }, { connectorId: id, kind: 'tool', key: 'retired' }]
    },
    assignableTargets: [{
      ...connectorDefaults, id, displayName: 'SDK',
      capabilities: [{ kind: 'tool', key: 'read', label: 'Read', description: '' }]
    }]
  });
  state.setConnectorPermission(id, false);
  state.setConnectorPermission(id, true);
  expect(state.grantedCapabilityCount(id)).toBe(2);
  expect(state.selectedChanges).toEqual({
    connectors: [{ connector_id: id, permission_status: 'disabled' }], capabilities: []
  });
  state.setCapabilityPermission({ connectorId: id, kind: 'tool', key: 'read' }, false);
  expect(state.grantedCapabilityCount(id)).toBe(1);
  expect(state.capabilityIsGranted({ connectorId: id, kind: 'tool', key: 'retired' })).toBe(true);
});

test('personal tool grants neither create nor remove connector access and survive access revocation', async (): Promise<void> => {
  const initial = unavailableGrantData();
  initial.assignableTargets = [{
    id: 'personal', displayName: 'Dinero', ...connectorDefaults, personal: true,
    capabilities: [{ kind: 'tool', key: 'Draft', label: 'Draft', description: '' }]
  }];
  const state = await loadedGroupEditor(initial);
  const tool = { connectorId: 'personal', kind: 'tool', key: 'Draft' } as const;
  state.setCapabilityPermission(tool, true);
  expect(state.connectorIsGranted('personal')).toBe(false);
  expect(state.capabilityIsGranted(tool)).toBe(true);
  state.setConnectorPermission('personal', true);
  state.setCapabilityPermission(tool, false);
  expect(state.connectorIsGranted('personal')).toBe(true);
  state.setCapabilityPermission(tool, true);
  state.setConnectorPermission('personal', false);
  expect(state.selectedChanges).toEqual({
    connectors: [],
    capabilities: [{ connector_id: 'personal', capability_kind: 'tool', capability_key: 'Draft', permission_status: 'enabled' }]
  });
});

test('inactive personal tool grants can be revoked without changing connector access', async (): Promise<void> => {
  const initial = unavailableGrantData();
  const personal = { id: 'available', displayName: 'Dinero', ...connectorDefaults, personal: true, capabilities: [] };
  initial.assignableTargets = [personal];
  const state = await loadedGroupEditor(initial);
  const tool = { connectorId: 'available', kind: 'tool', key: 'retained-tool' } as const;
  expect(state.inactiveCapabilityGrants(personal)).toEqual([tool]);
  state.setCapabilityPermission(tool, false);
  state.setCapabilityPermission(tool, true);
  expect(state.inactiveCapabilityGrants(personal)).toEqual([]);
  expect(state.selectedChanges).toEqual({
    connectors: [],
    capabilities: [{ connector_id: 'available', capability_kind: 'tool', capability_key: 'retained-tool', permission_status: 'disabled' }]
  });
});

describe('unavailable saved connector grants', () => {
  test('loads named unpublished presentation once across server updates without changing grants', async (): Promise<void> => {
    const initial = unavailableGrantData();
    const loader = createLoader(initial);
    loader.loadConnectorInventory.mockResolvedValue({ targets: initial.assignableTargets, summaries: [
      { id: 'z-unavailable', displayName: 'Retired search', publicationStatus: 'unpublished' },
      { id: 'other-unavailable', displayName: 'Other search', publicationStatus: 'published' }
    ] });
    const state = new GroupPermissionsState(recipient(), loader, { patchGroupConnectors: vi.fn() });
    await vi.waitFor(() => expect(state.unavailableGrantedConnectors).toContainEqual({ id: 'z-unavailable', displayName: 'Retired search', status: 'Unpublished' }));
    expect(state.unavailableGrantedConnectors).toContainEqual({ id: 'other-unavailable', displayName: 'Other search', status: 'Unavailable' });
    expect([...state.selectedConnectorIds]).toEqual(initial.snapshot.connectorIds);
    for (const grant of initial.snapshot.capabilities) expect(state.capabilityIsGranted(grant)).toBe(true);
    expect(state.hasUnsavedChanges).toBe(false);
    loader.loadGroup.mockResolvedValueOnce({ groupId: 'a', groupInstance: 'instance-a', connectorIds: ['z-unavailable'], capabilities: [] });
    state.setConnectorPermission('available', false);
    expect(await state.save()).toBe(true);
    expect(state.unavailableGrantedConnectors).toEqual([{ id: 'z-unavailable', displayName: 'Retired search', status: 'Unpublished' }]);
    expect(loader.loadConnectorInventory).toHaveBeenCalledOnce();
  });

  test('falls back to the exact connector ID for grants missing from inventory', async (): Promise<void> => {
    const loader = createLoader(unavailableGrantData());
    loader.loadGroup.mockResolvedValueOnce({ groupId: 'a', connectorIds: ['unknown'], capabilities: [], groupInstance: 'instance-a' });
    const state = new GroupPermissionsState(recipient(), loader, { patchGroupConnectors: vi.fn() });
    await ready(state);
    expect(state.editorError).toBeNull();
    expect(state.unavailableGrantedConnectors).toEqual([{ id: 'unknown', displayName: 'unknown', status: 'Unavailable' }]);
    state.removeUnavailableConnectorGrants('unknown');
    expect(state.canSave).toBe(true);
    state.discardSelectedDraft();
    expect(state.unavailableGrantedConnectorIds).toEqual(['unknown']);
  });

  test('refuses unavailable and unknown enables while allowing their revocation', async (): Promise<void> => {
    const initial = unavailableGrantData();
    const state = await loadedGroupEditor(initial);
    for (const connectorId of ['unknown', 'z-unavailable']) {
      state.setConnectorPermission(connectorId, true);
      state.setCapabilityPermission({ connectorId, kind: 'tool', key: 'new-tool' }, true);
    }
    expect([...state.selectedConnectorIds]).toEqual(initial.snapshot.connectorIds);
    for (const grant of initial.snapshot.capabilities) expect(state.capabilityIsGranted(grant)).toBe(true);
    expect(state.hasUnsavedChanges).toBe(false);
    state.setCapabilityPermission({ connectorId: 'z-unavailable', kind: 'tool', key: 'removed-tool' }, false);
    expect(state.capabilityIsGranted({ connectorId: 'z-unavailable', kind: 'tool', key: 'removed-tool' })).toBe(false);
    state.setConnectorPermission('z-unavailable', false);
    expect(state.selectedConnectorIds).not.toContain('z-unavailable');
  });

  test('only enables exact assignable connector, kind and key capability matches', async (): Promise<void> => {
    const initial = unavailableGrantData();
    initial.assignableTargets[0].capabilities = [{ kind: 'tool', key: 'search', label: 'Search', description: '' }];
    const state = await loadedGroupEditor(initial);
    for (const capability of [
      { connectorId: 'unknown', kind: 'tool' as const, key: 'search' },
      { connectorId: 'available', kind: 'prompt' as const, key: 'search' },
      { connectorId: 'available', kind: 'tool' as const, key: 'unknown' }
    ]) state.setCapabilityPermission(capability, true);
    expect(state.hasUnsavedChanges).toBe(false);
    const exact = { connectorId: 'available', kind: 'tool' as const, key: 'search' };
    state.setCapabilityPermission(exact, true);
    expect(state.capabilityIsGranted(exact)).toBe(true);
  });
  test('derives sorted unique IDs including capability-only grants without synthesizing permissions', async (): Promise<void> => {
    const initial = unavailableGrantData();
    const loader = createLoader(initial);
    const state = new GroupPermissionsState(recipient(), loader, { patchGroupConnectors: vi.fn() });
    await ready(state);

    expect(state.unavailableGrantedConnectorIds).toEqual(['capability-only', 'other-unavailable', 'z-unavailable']);
    expect([...state.selectedConnectorIds]).toEqual(initial.snapshot.connectorIds);
    for (const grant of initial.snapshot.capabilities) expect(state.capabilityIsGranted(grant)).toBe(true);
    expect(state.hasUnsavedChanges).toBe(false);
    expect(state.selectedChanges).toEqual({ connectors: [], capabilities: [] });
    expect(loader.loadGroup).toHaveBeenCalledOnce();
    expect(loader.loadConnectorInventory).toHaveBeenCalledOnce();
  });

  test('stages only disabled changes for the requested connector and all its capabilities', async (): Promise<void> => {
    const initial = unavailableGrantData();
    const state = await loadedGroupEditor(initial);

    state.removeUnavailableConnectorGrants('z-unavailable');

    expect(state.unavailableGrantedConnectorIds).toEqual(['capability-only', 'other-unavailable']);
    expect([...state.selectedConnectorIds]).toEqual(['available', 'other-unavailable']);
    expect(state.hasUnsavedChanges).toBe(true);
    expect(state.selectedChanges).toEqual({
      connectors: [{ connector_id: 'z-unavailable', permission_status: 'disabled' }],
      capabilities: [
        { connector_id: 'z-unavailable', capability_kind: 'prompt', capability_key: 'removed-prompt', permission_status: 'disabled' },
        { connector_id: 'z-unavailable', capability_kind: 'tool', capability_key: 'removed-tool', permission_status: 'disabled' }
      ]
    });
  });

  test('capability-only removal does not synthesize a connector disable or enable', async (): Promise<void> => {
    const state = await loadedGroupEditor(unavailableGrantData());
    state.removeUnavailableConnectorGrants('capability-only');

    expect(state.unavailableGrantedConnectorIds).toEqual(['other-unavailable', 'z-unavailable']);
    expect(state.selectedChanges).toEqual({
      connectors: [],
      capabilities: [{ connector_id: 'capability-only', capability_kind: 'resource', capability_key: 'removed-resource', permission_status: 'disabled' }]
    });
    const changes = state.selectedChanges;
    state.removeUnavailableConnectorGrants('capability-only');
    expect(state.selectedChanges).toEqual(changes);
  });

  test.each(['available', 'unknown'])('does not remove or create grants for %s targets', async (connectorId): Promise<void> => {
    const initial = unavailableGrantData();
    const state = await loadedGroupEditor(initial);
    state.removeUnavailableConnectorGrants(connectorId);
    expect([...state.selectedConnectorIds]).toEqual(initial.snapshot.connectorIds);
    for (const grant of initial.snapshot.capabilities) expect(state.capabilityIsGranted(grant)).toBe(true);
    expect(state.hasUnsavedChanges).toBe(false);
  });

  test('protects unavailable grants during a pending and failed post-save refresh', async (): Promise<void> => {
    const initial = unavailableGrantData();
    initial.snapshot.groupInstance = 'instance-a';
    const loader = createLoader(initial);
    const refresh = Promise.withResolvers<GroupPermissionSnapshot>();
    const state = new GroupPermissionsState(recipient(), loader, { patchGroupConnectors: () => Promise.resolve() });
    await ready(state);
    loader.loadGroup.mockReturnValueOnce(refresh.promise);
    state.setConnectorPermission('available', false);
    const saving = state.save();
    await vi.waitFor(() => expect(state.editorStatus).toBe('loading'));
    state.removeUnavailableConnectorGrants('z-unavailable');
    expect(state.hasUnsavedChanges).toBe(false);
    refresh.reject(new BrowserRequestError(503));
    expect(await saving).toBe(false);
    expect(state.editorStatus).toBe('failed');
    state.removeUnavailableConnectorGrants('z-unavailable');
    expect(state.hasUnsavedChanges).toBe(false);
    state.retrySelection();
    await ready(state);
    expect(state.unavailableGrantedConnectorIds).toContain('z-unavailable');
  });

});

describe('GroupPermissionsState public behavior', () => {
  test('aborts inventory on disposal and fences a late completion from the next selection', async (): Promise<void> => {
    const loader = createLoader(unavailableGrantData());
    const late = Promise.withResolvers<Awaited<ReturnType<typeof loader.loadConnectorInventory>>>();
    loader.loadConnectorInventory.mockReturnValueOnce(late.promise);
    const previous = new GroupPermissionsState(recipient(), loader, { patchGroupConnectors: vi.fn() });
    previous.dispose();
    const state = new GroupPermissionsState(recipient(), loader, { patchGroupConnectors: vi.fn() });
    await ready(state);
    expect(loader.loadConnectorInventory.mock.calls[0][0]?.aborted).toBe(true);
    late.resolve({ targets: targets('stale'), summaries: [] });
    await late.promise;
    expect(previous.connectors).toEqual([]);
    expect(state.connectors.map((target) => target.id)).toEqual(['available']);
  });

  test('partial success is cached independently while the failed resource retries', async (): Promise<void> => {
    const loader = createLoader(unavailableGrantData());
    loader.loadConnectorInventory.mockRejectedValueOnce(new BrowserRequestError(503));
    const state = new GroupPermissionsState(recipient(), loader, { patchGroupConnectors: vi.fn() });
    await vi.waitFor(() => expect(state.editorStatus).toBe('failed'));
    expect(state.hasUnsavedChanges).toBe(false);
    state.retrySelection();
    await ready(state);
    expect(loader.loadGroup).toHaveBeenCalledOnce();
    expect(loader.loadConnectorInventory).toHaveBeenCalledTimes(2);
  });

  test.each(['failed', 'mismatched'])('successful targets remain cached after a %s group detail', async (failure): Promise<void> => {
    const loader = createLoader(unavailableGrantData());
    if (failure === 'failed') loader.loadGroup.mockRejectedValueOnce(new BrowserRequestError(503));
    else loader.loadGroup.mockResolvedValueOnce({ groupId: 'b', groupInstance: 'wrong', connectorIds: ['wrong'], capabilities: [] });
    const state = new GroupPermissionsState(recipient(), loader, { patchGroupConnectors: vi.fn() });
    await vi.waitFor(() => expect(state.editorStatus).toBe('failed'));
    expect(state.connectors).toEqual([]);
    expect(state.canSave).toBe(false);
    state.retrySelection();
    await ready(state);
    expect(loader.loadGroup).toHaveBeenCalledTimes(2);
    expect(loader.loadConnectorInventory).toHaveBeenCalledOnce();
  });
});
