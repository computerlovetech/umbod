import { describe, expect, test, vi } from 'vitest';
import type { ConnectorPermissionTarget, GroupPermissionSnapshot } from '#lib/admin/group-permissions.js';
import { BrowserRequestError } from '#lib/admin/infrastructure/browser-request.js';
import type { GroupPermissionsLoader } from './group-permissions-loader';
import {
  GroupPermissionsState,
  type GroupPermissionSet,
  type GroupPermissionsInitialData
} from './group-permissions-state.svelte';

const data = (groups: string[]): GroupPermissionsInitialData => ({
  groups: groups.map((groupId) => ({ groupId, label: `Label ${groupId}`, description: 'Group description', revision: 1 })),
  preloadedGroup: null,
  assignableTargets: [],
  exactMatchGuidance: ''
});

const detail = (groupId: string, connectorIds: string[] = []): GroupPermissionSet => ({ groupId, connectorIds, capabilities: [] });
const targets = (id: string): ConnectorPermissionTarget[] => [{ id, displayName: id, description: '', capabilities: [] }];

class ControllableLoader implements GroupPermissionsLoader {
  groups = new Map<string, GroupPermissionSnapshot>();
  targetValue = targets('target');
  groupCalls: string[] = [];
  targetCalls = 0;
  groupFailures = new Set<string>();
  targetFailure = false;
  groupGate: ((value: GroupPermissionSet) => void) | null = null;
  targetGates: Array<(value: ConnectorPermissionTarget[]) => void> = [];

  async loadGroup(groupId: string): Promise<GroupPermissionSet> {
    this.groupCalls.push(groupId);
    if (this.groupFailures.delete(groupId)) throw new BrowserRequestError(503);
    if (this.groupGate !== null) return await new Promise((resolve) => { this.groupGate = resolve; });
    const value = this.groups.get(groupId);
    if (value === undefined) throw new Error(`missing ${groupId}`);
    return structuredClone(value);
  }

  async loadConnectorSummaries(): Promise<import('./group-permissions-loader').ConnectorPresentationSummary[]> {
    return [];
  }

  async loadAssignableTargets(): Promise<ConnectorPermissionTarget[]> {
    this.targetCalls += 1;
    if (this.targetFailure) {
      this.targetFailure = false;
      throw new BrowserRequestError(503);
    }
    if (this.targetGates.length > 0) return await new Promise((resolve) => this.targetGates.push(resolve));
    return structuredClone(this.targetValue);
  }
}

const ready = async (state: GroupPermissionsState): Promise<void> => {
  await vi.waitFor(() => expect(state.editorStatus).toBe('ready'));
};

const unavailableGrantData = (): GroupPermissionsInitialData => ({
  ...data(['a', 'b']),
  preloadedGroup: {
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

test('narrowing a Portable connector replaces broad access with exact remaining tool grants', (): void => {
  const id = 'portable:ffde2caa-90a0-4b14-a533-71eff5238487';
  const capabilities = ['read', 'write', 'list'].map((key) => ({ kind: 'tool' as const, key, label: key, description: '' }));
  const state = new GroupPermissionsState({
    groups: [{ groupId: 'team', label: 'Team', description: '', revision: 1 }],
    preloadedGroup: { groupId: 'team', groupInstance: 'instance', connectorIds: [id], capabilities: [{ connectorId: id, kind: 'tool', key: 'retired' }] },
    assignableTargets: [{ id, displayName: 'Portable', description: '', capabilities }],
    exactMatchGuidance: ''
  }, null, null);
  expect(state.grantedCapabilityCount(id)).toBe(3);
  state.setCapabilityPermissions(id, [capabilities[1]], false);
  expect(state.connectorIsGranted(id)).toBe(true);
  expect(state.toolIsGranted({ connectorId: id, operationName: 'write' })).toBe(false);
  expect(JSON.parse(state.selectedPermissionChangesJson)).toEqual({
    connectors: [{ connector_id: id, permission_status: 'disabled' }],
    capabilities: ['list', 'read', 'retired'].map((capability_key) => ({
      connector_id: id, capability_kind: 'tool', capability_key, permission_status: capability_key === 'retired' ? 'disabled' : 'enabled'
    }))
  });
  state.setCapabilityPermissions(id, capabilities, true);
  expect(state.grantsEveryTool(id)).toBe(false);
  state.setConnectorPermission(id, false);
  expect(state.connectorIsGranted(id)).toBe(false);
  expect(state.grantedCapabilityCount(id)).toBe(0);
});

test('personal tool grants neither create nor remove connector access and survive access revocation', (): void => {
  const initial = unavailableGrantData();
  initial.assignableTargets = [{
    id: 'personal', displayName: 'Dinero', description: '', personal: true,
    capabilities: [{ kind: 'tool', key: 'Draft', label: 'Draft', description: '' }]
  }];
  const state = new GroupPermissionsState(initial, null, null, new ControllableLoader());
  const tool = { connectorId: 'personal', kind: 'tool', key: 'Draft' } as const;
  state.setCapabilityPermission(tool, true);
  expect(state.connectorIsGranted('personal')).toBe(false);
  expect(state.capabilityIsGranted(tool)).toBe(true);
  state.setConnectorPermission('personal', true);
  state.setCapabilityPermission(tool, false);
  expect(state.connectorIsGranted('personal')).toBe(true);
  state.setCapabilityPermission(tool, true);
  state.setConnectorPermission('personal', false);
  expect(JSON.parse(state.selectedPermissionChangesJson)).toEqual({
    connectors: [],
    capabilities: [{ connector_id: 'personal', capability_kind: 'tool', capability_key: 'Draft', permission_status: 'enabled' }]
  });
});

test('inactive personal tool grants can be revoked without changing connector access', (): void => {
  const initial = unavailableGrantData();
  const personal = { id: 'available', displayName: 'Dinero', description: '', personal: true, capabilities: [] };
  initial.assignableTargets = [personal];
  const state = new GroupPermissionsState(initial, null, null, new ControllableLoader());
  const tool = { connectorId: 'available', kind: 'tool', key: 'retained-tool' } as const;
  expect(state.inactiveToolGrants(personal)).toEqual([tool]);
  state.setCapabilityPermission(tool, false);
  state.setCapabilityPermission(tool, true);
  expect(state.inactiveToolGrants(personal)).toEqual([]);
  expect(JSON.parse(state.selectedPermissionChangesJson)).toEqual({
    connectors: [],
    capabilities: [{ connector_id: 'available', capability_kind: 'tool', capability_key: 'retained-tool', permission_status: 'disabled' }]
  });
});

describe('unavailable saved connector grants', () => {
  test('loads named unpublished presentation once across workspace selections without changing grants', async (): Promise<void> => {
    const loader = new ControllableLoader();
    loader.groups.set('b', detail('b', ['z-unavailable']));
    const summaries = vi.spyOn(loader, 'loadConnectorSummaries').mockResolvedValue([
      { id: 'z-unavailable', displayName: 'Retired search', publicationStatus: 'unpublished' },
      { id: 'other-unavailable', displayName: 'Other search', publicationStatus: 'published' }
    ]);
    const initial = unavailableGrantData();
    const state = new GroupPermissionsState(initial, null, null, loader);
    await vi.waitFor(() => expect(state.unavailableGrantedConnectors).toContainEqual({ id: 'z-unavailable', displayName: 'Retired search', status: 'Unpublished' }));
    expect(state.unavailableGrantedConnectors).toContainEqual({ id: 'other-unavailable', displayName: 'Other search', status: 'Unavailable' });
    expect(state.selectedPermissionSet).toEqual(initial.preloadedGroup);
    expect(state.hasUnsavedChanges).toBe(false);
    state.selectGroup('b');
    await ready(state);
    expect(state.unavailableGrantedConnectors).toEqual([{ id: 'z-unavailable', displayName: 'Retired search', status: 'Unpublished' }]);
    expect(summaries).toHaveBeenCalledTimes(1);
  });

  test('lazily loads metadata after selection and tolerates lookup failure', async (): Promise<void> => {
    const loader = new ControllableLoader();
    loader.groups.set('a', { ...detail('a', ['unknown']), groupInstance: 'instance-a' });
    const summaries = vi.spyOn(loader, 'loadConnectorSummaries').mockRejectedValue(new Error('Unavailable'));
    const state = new GroupPermissionsState(data(['a']), null, null, loader);
    expect(summaries).not.toHaveBeenCalled();
    state.selectGroup('a');
    await ready(state);
    expect(summaries).toHaveBeenCalledTimes(1);
    expect(state.editorError).toBeNull();
    expect(state.unavailableGrantedConnectors).toEqual([{ id: 'unknown', displayName: 'unknown', status: 'Unavailable' }]);
    state.removeUnavailableConnectorGrants('unknown');
    expect(state.canSave).toBe(true);
    state.discardSelectedDraft();
    expect(state.unavailableGrantedConnectorIds).toEqual(['unknown']);
  });

  test('aborts metadata and fences completion after disposal even when the loader ignores cancellation', async (): Promise<void> => {
    const loader = new ControllableLoader();
    let complete!: (value: import('./group-permissions-loader').ConnectorPresentationSummary[]) => void;
    let signal: AbortSignal | undefined;
    vi.spyOn(loader, 'loadConnectorSummaries').mockImplementation((requestSignal?: AbortSignal) => {
      signal = requestSignal;
      return new Promise((resolve) => { complete = resolve; });
    });
    const state = new GroupPermissionsState(unavailableGrantData(), null, null, loader);
    const before = state.unavailableGrantedConnectors;
    state.dispose();
    expect(signal?.aborted).toBe(true);
    complete([{ id: 'z-unavailable', displayName: 'Obsolete', publicationStatus: 'unpublished' }]);
    await Promise.resolve();
    expect(state.unavailableGrantedConnectors).toEqual(before);
  });

  test('refuses unavailable and unknown enables while allowing their revocation', (): void => {
    const initial = unavailableGrantData();
    const state = new GroupPermissionsState(initial, null, null, new ControllableLoader());
    for (const connectorId of ['unknown', 'z-unavailable']) {
      state.setConnectorPermission(connectorId, true);
      state.setCapabilityPermission({ connectorId, kind: 'tool', key: 'new-tool' }, true);
    }
    expect(state.selectedPermissionSet).toEqual(initial.preloadedGroup);
    expect(state.hasUnsavedChanges).toBe(false);
    state.setCapabilityPermission({ connectorId: 'z-unavailable', kind: 'tool', key: 'removed-tool' }, false);
    expect(state.selectedPermissionSet?.capabilities).not.toContainEqual({ connectorId: 'z-unavailable', kind: 'tool', key: 'removed-tool' });
    state.setConnectorPermission('z-unavailable', false);
    expect(state.selectedPermissionSet?.connectorIds).not.toContain('z-unavailable');
  });

  test('only enables exact assignable connector, kind and key capability matches', (): void => {
    const initial = unavailableGrantData();
    initial.assignableTargets[0].capabilities = [{ kind: 'tool', key: 'search', label: 'Search', description: '' }];
    const state = new GroupPermissionsState(initial, null, null, new ControllableLoader());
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
  test('derives sorted unique IDs including capability-only grants without synthesizing permissions', () => {
    const initial = unavailableGrantData();
    const loader = new ControllableLoader();
    const state = new GroupPermissionsState(initial, null, null, loader);

    expect(state.unavailableGrantedConnectorIds).toEqual(['capability-only', 'other-unavailable', 'z-unavailable']);
    expect(state.selectedPermissionSet).toEqual(initial.preloadedGroup);
    expect(state.hasUnsavedChanges).toBe(false);
    expect(JSON.parse(state.selectedPermissionChangesJson)).toEqual({ connectors: [], capabilities: [] });
    expect(loader.groupCalls).toEqual([]);
    expect(loader.targetCalls).toBe(0);
  });

  test('stages only disabled changes for the requested connector and all its capabilities', () => {
    const initial = unavailableGrantData();
    const state = new GroupPermissionsState(initial, null, null, new ControllableLoader());
    const otherGroups = state.groups.filter((group) => group.groupId !== 'a');

    state.removeUnavailableConnectorGrants('z-unavailable');

    expect(state.unavailableGrantedConnectorIds).toEqual(['capability-only', 'other-unavailable']);
    expect(state.selectedPermissionSet).toEqual({
      ...initial.preloadedGroup,
      connectorIds: ['available', 'other-unavailable'],
      capabilities: initial.preloadedGroup?.capabilities.filter((capability) => capability.connectorId !== 'z-unavailable')
    });
    expect(state.groups.find((group) => group.groupId === 'a')).toEqual(initial.preloadedGroup);
    expect(state.groups.filter((group) => group.groupId !== 'a')).toEqual(otherGroups);
    expect(state.hasUnsavedChanges).toBe(true);
    expect(JSON.parse(state.selectedPermissionChangesJson)).toEqual({
      connectors: [{ connector_id: 'z-unavailable', permission_status: 'disabled' }],
      capabilities: [
        { connector_id: 'z-unavailable', capability_kind: 'prompt', capability_key: 'removed-prompt', permission_status: 'disabled' },
        { connector_id: 'z-unavailable', capability_kind: 'tool', capability_key: 'removed-tool', permission_status: 'disabled' }
      ]
    });
  });

  test('capability-only removal does not synthesize a connector disable or enable', () => {
    const state = new GroupPermissionsState(unavailableGrantData(), null, null, new ControllableLoader());
    state.removeUnavailableConnectorGrants('capability-only');

    expect(state.unavailableGrantedConnectorIds).toEqual(['other-unavailable', 'z-unavailable']);
    expect(JSON.parse(state.selectedPermissionChangesJson)).toEqual({
      connectors: [],
      capabilities: [{ connector_id: 'capability-only', capability_kind: 'resource', capability_key: 'removed-resource', permission_status: 'disabled' }]
    });
    const changes = state.selectedPermissionChangesJson;
    state.removeUnavailableConnectorGrants('capability-only');
    expect(state.selectedPermissionChangesJson).toBe(changes);
  });

  test.each(['available', 'unknown'])('does not remove or create grants for %s targets', (connectorId) => {
    const initial = unavailableGrantData();
    const state = new GroupPermissionsState(initial, null, null, new ControllableLoader());
    state.removeUnavailableConnectorGrants(connectorId);
    expect(state.selectedPermissionSet).toEqual(initial.preloadedGroup);
    expect(state.hasUnsavedChanges).toBe(false);
  });

  test.each(['loading', 'failed'] as const)('does not stage removal while editor is %s', async (status) => {
    const initial = unavailableGrantData();
    const loader = new ControllableLoader();
    loader.targetFailure = true;
    const state = new GroupPermissionsState(initial, null, null, loader);
    state.markGroupSaveRejected('a', 'Reload targets');
    if (status === 'failed') await vi.waitFor(() => expect(state.editorStatus).toBe('failed'));
    expect(state.editorStatus).toBe(status);
    state.removeUnavailableConnectorGrants('z-unavailable');
    expect(state.selectedPermissionSet).toEqual(initial.preloadedGroup);
    expect(state.hasUnsavedChanges).toBe(false);
  });

  test('does not stage removal without a selected group', () => {
    const state = new GroupPermissionsState(data(['a']), null, null, new ControllableLoader());
    state.removeUnavailableConnectorGrants('unknown');
    expect(state.editorStatus).toBe('unselected');
    expect(state.unavailableGrantedConnectorIds).toEqual([]);
    expect(state.selectedPermissionSet).toBeNull();
    expect(state.hasUnsavedChanges).toBe(false);
  });
});

describe('GroupPermissionsState public behavior', () => {
  test('reconciles catalogue additions and removals without losing retained selection or drafts', async (): Promise<void> => {
    const loader = new ControllableLoader();
    loader.groups.set('a', detail('a'));
    loader.groups.set('b', detail('b'));
    const state = new GroupPermissionsState(data(['a', 'b']), null, null, loader);
    state.selectGroup('a');
    await ready(state);
    state.setConnectorPermission('target', true);
    state.selectGroup('b');
    const updated = [{ ...data(['a']).groups[0], label: 'Renamed', description: 'Updated' }, ...data(['c']).groups];
    state.synchronizeCatalogue(updated);
    expect(state.groups.map((group) => group.groupId)).toEqual(['a', 'c']);
    expect(state.groupMetadata('a')?.label).toBe('Renamed');
    expect(state.selectedGroupId).toBe('a');
    expect(state.selectedPermissionSet?.connectorIds).toEqual(['target']);
    expect(state.hasUnsavedChanges).toBe(true);
    expect(state.unsavedChangesWarning).toBeNull();
    state.selectGroup('b');
    expect(state.selectedGroupId).toBe('a');
    state.synchronizeCatalogue(data(['c']).groups);
    expect(state.selectedGroupId).toBeNull();
    expect(state.selectedPermissionSet).toBeNull();
    expect(state.editorStatus).toBe('unselected');
    expect(state.hasUnsavedChanges).toBe(false);
    state.markGroupSaved('a');
    expect(state.selectedGroupId).toBeNull();
  });

  test('fences removed group responses and cannot reuse their old cache after re-addition', async (): Promise<void> => {
    let complete!: (value: GroupPermissionSet) => void;
    const loader: GroupPermissionsLoader = {
      loadGroup: vi.fn().mockImplementationOnce(() => new Promise<GroupPermissionSet>((resolve) => { complete = resolve; })).mockResolvedValue(detail('a', ['fresh'])),
      loadConnectorSummaries: async (): Promise<[]> => [],
      loadAssignableTargets: async (): Promise<ConnectorPermissionTarget[]> => targets('target')
    };
    const state = new GroupPermissionsState(data(['a']), null, null, loader);
    state.selectGroup('a');
    state.synchronizeCatalogue([]);
    complete(detail('a', ['obsolete']));
    await Promise.resolve();
    await Promise.resolve();
    expect(state.selectedGroupId).toBeNull();
    expect(state.editorStatus).toBe('unselected');
    expect(state.connectors).toEqual([]);
    state.synchronizeCatalogue(data(['a']).groups);
    state.selectGroup('a');
    await ready(state);
    expect(state.selectedPermissionSet?.connectorIds).toEqual(['fresh']);
    expect(loader.loadGroup).toHaveBeenCalledTimes(2);
  });

  test('retains central metadata separately from permission detail caches', async (): Promise<void> => {
    const initial = data(['a', 'b']);
    const loader = new ControllableLoader();
    loader.groups.set('a', detail('a'));
    loader.groups.set('b', detail('b'));
    const state = new GroupPermissionsState(initial, null, null, loader);
    state.selectGroup('a');
    await ready(state);
    state.selectGroup('b');
    await ready(state);
    state.selectGroup('a');
    await ready(state);
    expect(state.groupMetadata('a')).toEqual(initial.groups[0]);
    expect(state.groupMetadata('b')).toEqual(initial.groups[1]);
    expect(state.selectedPermissionSet).toEqual(detail('a'));
  });

  test('uses server-preloaded selection without hydration requests', () => {
    const loader = new ControllableLoader();
    const initialData = data(['a']);
    initialData.preloadedGroup = detail('a', ['preloaded']);
    initialData.assignableTargets = targets('preloaded');
    const state = new GroupPermissionsState(initialData, null, null, loader);

    expect(state.selectedGroupId).toBe('a');
    expect(state.editorStatus).toBe('ready');
    expect(state.selectedPermissionSet?.connectorIds).toEqual(['preloaded']);
    expect(state.connectors).toEqual(targets('preloaded'));
    expect(loader.groupCalls).toEqual([]);
    expect(loader.targetCalls).toBe(0);
  });

  test('a late selection response cannot overwrite active targets', async () => {
    const loader = new ControllableLoader();
    loader.groups.set('a', detail('a'));
    loader.groups.set('b', detail('b'));
    loader.targetGates.push(() => undefined);
    const state = new GroupPermissionsState(data(['a', 'b']), null, null, loader);
    state.selectGroup('a');
    await vi.waitFor(() => expect(loader.targetCalls).toBe(1));
    state.selectGroup('b');
    await vi.waitFor(() => expect(loader.targetCalls).toBe(2));
    loader.targetGates[2]?.(targets('current'));
    await ready(state);
    loader.targetGates[1]?.(targets('stale'));
    await Promise.resolve();
    expect(state.connectors.map((target) => target.id)).toEqual(['current']);
  });

  test('partial success is cached independently while the failed resource retries', async () => {
    const loader = new ControllableLoader();
    loader.groups.set('a', detail('a'));
    loader.targetFailure = true;
    const state = new GroupPermissionsState(data(['a']), null, null, loader);
    state.selectGroup('a');
    await vi.waitFor(() => expect(state.editorStatus).toBe('failed'));
    state.retrySelection();
    await ready(state);
    expect(loader.groupCalls).toEqual(['a']);
    expect(loader.targetCalls).toBe(2);
  });

  test('successful targets remain cached when group detail fails', async () => {
    const loader = new ControllableLoader();
    loader.groups.set('a', detail('a'));
    loader.groupFailures.add('a');
    const state = new GroupPermissionsState(data(['a']), null, null, loader);
    state.selectGroup('a');
    await vi.waitFor(() => expect(state.editorStatus).toBe('failed'));
    state.retrySelection();
    await ready(state);
    expect(loader.groupCalls).toEqual(['a', 'a']);
    expect(loader.targetCalls).toBe(1);
  });

  test('discard removes the previous selected group draft', async () => {
    const loader = new ControllableLoader();
    loader.groups.set('a', detail('a'));
    loader.groups.set('b', detail('b'));
    const state = new GroupPermissionsState(data(['a', 'b']), null, null, loader);
    state.selectGroup('a');
    await ready(state);
    state.setConnectorPermission('target', true);
    state.selectGroup('b');
    state.resolveUnsavedChanges('discard');
    await ready(state);
    state.selectGroup('a');
    await ready(state);
    expect(state.hasUnsavedChanges).toBe(false);
  });

  test('rejected save preserves draft and invalidates assignable targets', async () => {
    const loader = new ControllableLoader();
    loader.groups.set('a', detail('a'));
    const state = new GroupPermissionsState(data(['a']), null, null, loader);
    state.selectGroup('a');
    await ready(state);
    state.setConnectorPermission('target', true);
    state.markGroupSaveRejected('a', 'Could not save permissions');
    await ready(state);
    expect(state.hasUnsavedChanges).toBe(true);
    expect(loader.targetCalls).toBe(2);
  });

  test('successful save always reloads canonical group detail', async () => {
    const loader = new ControllableLoader();
    loader.groups.set('a', detail('a'));
    const state = new GroupPermissionsState(data(['a']), null, null, loader);
    state.selectGroup('a');
    await ready(state);
    state.setConnectorPermission('target', true);
    loader.groups.set('a', detail('a', ['canonical']));
    state.markGroupSaved('a');
    await ready(state);
    expect(state.selectedPermissionSet?.connectorIds).toEqual(['canonical']);
    expect(loader.groupCalls).toEqual(['a', 'a']);
  });

  test('deletion synchronization prunes cached detail before re-registration', async () => {
    const loader = new ControllableLoader();
    loader.groups.set('a', detail('a', ['old']));
    const state = new GroupPermissionsState(data(['a']), null, null, loader);
    state.selectGroup('a');
    await ready(state);
    state.synchronizeServerData(data([]), null, null);
    loader.groups.set('a', detail('a', ['new']));
    state.synchronizeServerData(data(['a']), null, 'a');
    await ready(state);
    expect(state.selectedPermissionSet?.connectorIds).toEqual(['new']);
    expect(loader.groupCalls).toEqual(['a', 'a']);
  });
});
