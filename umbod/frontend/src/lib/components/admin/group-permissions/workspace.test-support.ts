import { InMemoryNamespaceAdministration } from '../../../../../tests/support/filesystem/in-memory-namespace-administration';
import type { NamespaceAdministration } from '#lib/admin/filesystem/namespaces-port.js';
import { vi, type Mock, type MockInstance } from 'vitest';
import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import type { GroupSkillGrants } from '#lib/admin/skill-grants/port.js';
import type { GroupSkills } from '#lib/admin/skill-grants/domain/schemas.js';
import type { GroupPermissionSet } from '#lib/admin/group-permissions.js';
import { InMemoryGroupPermissionsLoader } from './group-permissions-loader';
import type { GroupPermissionsSaver } from './group-permissions-saver';
import { GroupPermissionsWorkspaceState } from './group-permissions-workspace-state.svelte';

interface WorkspaceFixture {
  state: GroupPermissionsWorkspaceState;
  catalogue: CatalogueGroup[];
  loader: InMemoryGroupPermissionsLoader;
  detail: MockInstance<InMemoryGroupPermissionsLoader['loadGroup']>;
  targets: MockInstance<InMemoryGroupPermissionsLoader['loadAssignableTargets']>;
  save: Mock<(groupId: string) => Promise<GroupPermissionSet>>;
  writeSelectedGroup: Mock<(groupId: string) => void>;
  listSkills: Mock<GroupSkillGrants['listForGroup']>;
}

export const createWorkspace = (saver?: GroupPermissionsSaver, namespaces: NamespaceAdministration = new InMemoryNamespaceAdministration([], ['a', 'b'])): WorkspaceFixture => {
  const catalogue: CatalogueGroup[] = ['a', 'b'].map((group_id) => ({ group_id, label: group_id === 'a' ? 'Operators' : 'Readers', description: '', revision: 1 }));
  const loader = new InMemoryGroupPermissionsLoader(new Map(catalogue.map((group) => [group.group_id, { groupId: group.group_id, connectorIds: [], capabilities: [] }])), [{ id: 'reports', displayName: 'Reports', description: '', capabilities: [] }]);
  const save = vi.fn((groupId: string): Promise<GroupPermissionSet> => Promise.resolve({ groupId, connectorIds: ['reports'], capabilities: [] }));
  const detail = vi.spyOn(loader, 'loadGroup');
  const targets = vi.spyOn(loader, 'loadAssignableTargets');
  const writeSelectedGroup = vi.fn<(groupId: string) => void>();
  const listSkills = vi.fn<GroupSkillGrants['listForGroup']>((groupId): Promise<GroupSkills> => Promise.resolve({ group_id: groupId, items: [] }));
  const state = new GroupPermissionsWorkspaceState(() => catalogue, loader, saver ?? { save }, () => null, namespaces, { listForGroup: listSkills }, null, writeSelectedGroup);
  return { state, catalogue, loader, detail, targets, save, writeSelectedGroup, listSkills };
};
