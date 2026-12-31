import { expect, it, vi, type Mock } from 'vitest';
import type { GroupTargetGrants } from '#lib/admin/permission-targets.js';
import { GroupPermissionsWorkspaceState } from './group-permissions-workspace-state.svelte';
import { InMemoryGroupPermissionsLoader, recipient } from './group-editor.test-support';

function createWorkspace(): { state: GroupPermissionsWorkspaceState; read: Mock<GroupTargetGrants['groupFilesystem']> } {
  const read = vi.fn<GroupTargetGrants['groupFilesystem']>().mockResolvedValue({
    ...recipient(), can_edit: true, nodes: [], namespaces: [{
      namespace_id: 'research', root_node_id: 'root', name: 'Research', description: '', direct: 'none', revision: 1
    }]
  });
  const api: GroupTargetGrants = {
    groupConnectors: vi.fn(), groupSkills: vi.fn(), groupExposure: vi.fn(),
    groupFilesystem: read,
    patchGroupConnectors: vi.fn(), patchGroupSkill: vi.fn(), patchGroupExposure: vi.fn(), patchGroupFilesystem: vi.fn()
  };
  return { state: new GroupPermissionsWorkspaceState(recipient(), new InMemoryGroupPermissionsLoader(new Map(), []), api, { list: vi.fn() }), read };
}

it('blocks departure through the authoritative namespace refresh', async (): Promise<void> => {
  const { state, read } = createWorkspace();
  state.activate('filesystem');
  const files = state.namespaces;
  if (!files) throw new Error('Missing namespace editor');
  await vi.waitFor(() => expect(files.canAssignAccess).toBe(true));
  files.stageAccess('research', 'read');
  expect(state.dirty).toBe(true);
  const pending = Promise.withResolvers<Awaited<ReturnType<GroupTargetGrants['groupFilesystem']>>>();
  read.mockReturnValueOnce(pending.promise);
  const writing = files.savePermissions();
  await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  expect(state.busy).toBe(true);
  pending.resolve({ ...recipient(), can_edit: true, nodes: [], namespaces: [] });
  await writing;
  expect(state.busy).toBe(false);
  expect(state.dirty).toBe(false);
  state.dispose();
});

it('ignores activation after disposal', (): void => {
  const { state, read } = createWorkspace();
  state.dispose();
  state.activate('filesystem');
  expect(state.namespaces).toBeNull();
  expect(read).not.toHaveBeenCalled();
});
