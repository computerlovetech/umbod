import { InMemoryNamespaceAdministration } from '../../../../../tests/support/filesystem/in-memory-namespace-administration';
import type { NamespaceAdministration } from '#lib/admin/filesystem/namespaces-port.js';
import { vi, type Mock, type MockInstance } from 'vitest';
import type { InternalProviders } from '#lib/admin/tool-exposure.js';
import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import type { GroupSkillGrants } from '#lib/admin/skill-grants/port.js';
import { InMemorySkillGrants } from '#lib/admin/skill-grants/in-memory-skill-grants.test-support.js';
import type { ConnectorPermissionWriteResult, GroupPermissionSnapshot } from '#lib/admin/group-permissions.js';
import { InMemoryGroupPermissionsLoader } from './group-permissions-loader';
import type { GroupPermissionsSaver } from './group-permissions-saver';
import { GroupPermissionsWorkspaceState } from './group-permissions-workspace-state.svelte';
import { InMemorySkillSources } from '#lib/admin/skill-sources/in-memory.test-support.js';
import { SkillGrantsState } from './skill-grants-state.svelte.js';

interface WorkspaceFixture {
  state: GroupPermissionsWorkspaceState;
  catalogue: CatalogueGroup[];
  loader: InMemoryGroupPermissionsLoader;
  detail: MockInstance<InMemoryGroupPermissionsLoader['loadGroup']>;
  targets: MockInstance<InMemoryGroupPermissionsLoader['loadAssignableTargets']>;
  save: Mock<GroupPermissionsSaver['save']>;
  writeSelectedGroup: Mock<(groupId: string) => void>;
  listSkills: MockInstance<GroupSkillGrants['listForGroup']>;
}

export const createWorkspace = (saver?: GroupPermissionsSaver, namespaces: NamespaceAdministration = new InMemoryNamespaceAdministration([], ['a', 'b']), internalProviders: InternalProviders = { list: () => Promise.resolve([]), exposure: vi.fn() }): WorkspaceFixture => {
  const catalogue: CatalogueGroup[] = ['a', 'b'].map((group_id) => ({ group_id, label: group_id === 'a' ? 'Operators' : 'Readers', description: '', revision: 1 }));
  const groups = new Map<string, GroupPermissionSnapshot>(catalogue.map((group) => [group.group_id, { groupId: group.group_id, groupInstance: `instance-${group.group_id}`, connectorIds: [], capabilities: [] }]));
  const loader = new InMemoryGroupPermissionsLoader(groups, [{ id: 'reports', displayName: 'Reports', description: '', capabilities: [] }]);
  const save = vi.fn<GroupPermissionsSaver['save']>((groupId, groupInstance): Promise<ConnectorPermissionWriteResult> => {
    groups.set(groupId, { groupId, groupInstance, connectorIds: ['reports'], capabilities: [] });
    return Promise.resolve('saved');
  });
  const detail = vi.spyOn(loader, 'loadGroup');
  const targets = vi.spyOn(loader, 'loadAssignableTargets');
  const writeSelectedGroup = vi.fn<(groupId: string) => void>();
  const skills = new InMemorySkillGrants(catalogue.map(({ group_id }) => ({ group_id, items: [], groupInstance: null })));
  const listSkills = vi.spyOn(skills, 'listForGroup');
  const state = new GroupPermissionsWorkspaceState(() => catalogue, loader, saver ?? { save }, namespaces, internalProviders, new SkillGrantsState(skills, new InMemorySkillSources()), null, writeSelectedGroup);
  return { state, catalogue, loader, detail, targets, save, writeSelectedGroup, listSkills };
};
