import type { GroupPermissionTarget } from '#lib/admin/permission-targets.js';
import { expect, vi, type Mock } from 'vitest';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import type { ConnectorPermissionTarget, GroupPermissionSet, GroupPermissionSnapshot } from '#lib/admin/group-permissions.js';
import type { ConnectorInventory, ConnectorPresentationSummary, GroupPermissionsLoader } from './group-permissions-loader';
import { GroupPermissionsState } from './group-permissions-state.svelte';

export const connectorDefaults = {
  iconUrl: '', directOnly: false, exposure: { revision: 0, default_mode: 'direct' }
} as const;

export class InMemoryGroupPermissionsLoader implements GroupPermissionsLoader {
  constructor(
    private readonly groups: Map<string, GroupPermissionSnapshot>,
    private readonly targets: ConnectorPermissionTarget[],
    private readonly summaries: ConnectorPresentationSummary[] = []
  ) {}

  loadConnectorInventory(): Promise<ConnectorInventory> {
    return Promise.resolve(structuredClone({ targets: this.targets, summaries: this.summaries }));
  }

  loadGroup({ group_id, target }: GroupPermissionTarget): Promise<GroupPermissionSnapshot> {
    const group = this.groups.get(group_id);
    if (group?.groupInstance !== target.target_id) return Promise.reject(new Error(`Unknown group ${group_id}`));
    return Promise.resolve(structuredClone(group));
  }

  loadAssignableTargets(): Promise<ConnectorPermissionTarget[]> {
    return Promise.resolve(structuredClone(this.targets));
  }
}

export type GroupEditorData = {
  snapshot: GroupPermissionSet & { groupInstance?: string };
  assignableTargets: ConnectorPermissionTarget[];
};

type Loader = { [K in keyof GroupPermissionsLoader]: Mock<GroupPermissionsLoader[K]> };

export function recipient(group_id = 'a'): GroupPermissionTarget {
  return { group_id, target: { kind: 'group', target_id: 'instance-' + group_id } };
}

export function createLoader({ snapshot, assignableTargets }: GroupEditorData): Loader {
  return {
    loadGroup: vi.fn<GroupPermissionsLoader['loadGroup']>().mockResolvedValue({ groupInstance: recipient(snapshot.groupId).target.target_id, ...snapshot }),
    loadAssignableTargets: vi.fn<GroupPermissionsLoader['loadAssignableTargets']>().mockResolvedValue(assignableTargets),
    loadConnectorInventory: vi.fn<GroupPermissionsLoader['loadConnectorInventory']>().mockResolvedValue({ targets: assignableTargets, summaries: [] })
  };
}

export async function loadedGroupEditor(data: GroupEditorData): Promise<GroupPermissionsState> {
  const state = new GroupPermissionsState(recipient(data.snapshot.groupId), createLoader(data), { patchGroupConnectors: vi.fn() });
  await afterPendingUpdates(() => expect(state.editorStatus).toBe('ready'));
  return state;
}
