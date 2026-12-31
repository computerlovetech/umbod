import { expect, test, vi, type Mock } from 'vitest';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupFilesystemView, GroupPermissionTarget, GroupTargetGrants } from '#lib/admin/permission-targets.js';
import { InMemoryNamespaceAdministration } from '../../../../../tests/support/filesystem/in-memory-namespace-administration';
import { NamespaceManagementState } from '../filesystem/namespace-management-state.svelte';
import { GroupNamespaces } from './group-namespaces.svelte';

const recipient: GroupPermissionTarget = {
  group_id: 'A / B+C', target: { kind: 'group', target_id: 'a'.repeat(32) }
};
const research = crypto.randomUUID();
const archives = crypto.randomUUID();

type Fixture = {
  state: GroupNamespaces;
  read: Mock<GroupTargetGrants['groupFilesystem']>;
  patch: Mock<GroupTargetGrants['patchGroupFilesystem']>;
  view: GroupFilesystemView;
};

function fixture(group: GroupPermissionTarget = recipient): Fixture {
  const view: GroupFilesystemView = {
    ...group, can_edit: true,
    namespaces: [
      { namespace_id: research, root_node_id: crypto.randomUUID(), name: 'Research', description: 'Reports', direct: 'read', revision: 3 },
      { namespace_id: archives, root_node_id: crypto.randomUUID(), name: 'Archives', description: '', direct: 'none', revision: 7 }
    ],
    nodes: [{ resource: { kind: 'filesystem_node', node_id: crypto.randomUUID(), issuer: 'managed', scope: 'node_only' }, action: 'read' }]
  };
  const read = vi.fn<GroupTargetGrants['groupFilesystem']>().mockResolvedValue(view);
  const patch = vi.fn<GroupTargetGrants['patchGroupFilesystem']>().mockResolvedValue(undefined);
  return { state: new GroupNamespaces(group, { groupFilesystem: read, patchGroupFilesystem: patch }), read, patch, view };
}

test('isolates drafts by instance even for identical names and drops reverted changes', async (): Promise<void> => {
  const { state, patch } = fixture();
  const replacement = fixture({ ...recipient, target: { kind: 'group', target_id: 'b'.repeat(32) } });
  await state.load();
  await replacement.state.load();
  state.stageAccess(research, 'read_write');
  expect(state.namespaces[0].direct).toBe('read_write');
  expect(state.canSavePermissions).toBe(true);
  expect(replacement.state.namespaces[0].direct).toBe('read');
  expect(replacement.state.hasUnsavedChanges).toBe(false);
  state.stageAccess(research, 'read');
  state.stageAccess(archives, 'invalid');
  state.stageAccess('missing', 'read');
  expect(state.hasUnsavedChanges).toBe(false);
  await state.savePermissions();
  expect(patch).not.toHaveBeenCalled();
});

test('only sends the changed namespace and uses the refreshed policy revision on revoke', async (): Promise<void> => {
  const { state, read, patch, view } = fixture();
  await state.load();
  state.stageAccess(research, 'read_write');
  const [row, other] = view.namespaces;
  read.mockResolvedValueOnce({ ...view, namespaces: [{ ...row, name: 'Renamed', revision: 9, direct: 'read_write' }, other] });
  await state.savePermissions();
  expect(read).toHaveBeenLastCalledWith(recipient, expect.any(AbortSignal));
  expect(state.namespaces[0]).toEqual({ id: research, name: 'Renamed', description: 'Reports', direct: 'read_write' });
  expect(state.hasUnsavedChanges).toBe(false);
  state.stageAccess(research, 'none');
  read.mockResolvedValueOnce({ ...view, namespaces: [{ ...row, revision: 10, direct: 'none' }, other] });
  await state.savePermissions();
  expect(state.namespaces[0].direct).toBe('none');
  const resource = { kind: 'filesystem_namespace', namespace_id: research };
  expect(patch.mock.calls).toEqual([
    [recipient, { operation: 'set_namespace_access', resource, access: 'read_write', expected_revision: 3 }, expect.any(AbortSignal)],
    [recipient, { operation: 'set_namespace_access', resource, access: 'none', expected_revision: 9 }, expect.any(AbortSignal)]
  ]);
});

test('acknowledges a partial save and retries only the outstanding draft on explicit save', async (): Promise<void> => {
  const { state, read, patch, view } = fixture();
  await state.load();
  state.stageAccess(research, 'none');
  state.stageAccess(archives, 'read');
  patch.mockResolvedValueOnce(undefined).mockRejectedValueOnce(new HttpError(503, 'Unavailable', {}));
  const [row, other] = view.namespaces;
  const committed = { ...row, direct: 'none' as const, revision: 4 };
  read.mockResolvedValueOnce({ ...view, namespaces: [committed, other] });
  await state.savePermissions();
  expect(state.permissionError).toContain('1 namespace change');
  expect(state.permissionError).toContain('Unsaved changes remain');
  expect(state.namespaces[0].direct).toBe('none');
  expect(state.namespaces[1].direct).toBe('read');
  expect(state.canSavePermissions).toBe(true);
  expect(patch).toHaveBeenCalledTimes(2);
  read.mockResolvedValueOnce({ ...view, namespaces: [committed, { ...other, direct: 'read', revision: 8 }] });
  await state.savePermissions();
  expect(patch).toHaveBeenCalledTimes(3);
  expect(patch).toHaveBeenLastCalledWith(recipient, {
    operation: 'set_namespace_access', resource: { kind: 'filesystem_namespace', namespace_id: archives }, access: 'read', expected_revision: 7
  }, expect.any(AbortSignal));
  expect(state.hasUnsavedChanges).toBe(false);
  expect(state.permissionError).toBe('');
});

test('a partial refresh cannot silently rebase a remaining draft after a concurrent edit', async (): Promise<void> => {
  const { state, patch, read, view } = fixture();
  await state.load();
  state.stageAccess(research, 'none');
  state.stageAccess(archives, 'read');
  patch.mockResolvedValueOnce(undefined).mockRejectedValueOnce(new HttpError(503, 'Unavailable', {}));
  const [row, other] = view.namespaces;
  read.mockResolvedValue({ ...view, namespaces: [
    { ...row, direct: 'none', revision: 4 }, { ...other, direct: 'read_write', revision: 8 }
  ] });
  await state.savePermissions();
  expect(state.needsReload).toBe(true);
  expect(state.canSavePermissions).toBe(false);
  await state.savePermissions();
  expect(patch).toHaveBeenCalledTimes(2);
  state.requestReload();
  expect(state.reloadConfirmation).toBe(true);
  state.resolveReload('cancel');
  await state.load();
  expect(read).toHaveBeenCalledTimes(2);
  expect(state.namespaces[1].direct).toBe('read');
  state.requestReload();
  state.resolveReload('discard');
  await vi.waitFor(() => expect(state.busy).toBe(false));
  expect(state.namespaces[1].direct).toBe('read_write');
  expect(state.needsReload).toBe(false);
  expect(state.hasUnsavedChanges).toBe(false);
  expect(state.canAssignAccess).toBe(true);
});

test('metadata stays committed when an independently staged grant conflicts at its original revision', async (): Promise<void> => {
  const { state, patch, view } = fixture();
  const [row] = view.namespaces;
  const memory = new InMemoryNamespaceAdministration([{
    id: research, name: row.name, description: row.description, revision: row.revision, root_revision: 5,
    root_node_id: row.root_node_id, groups: [{ group_id: recipient.group_id, access: 'read' }, { group_id: 'Other', access: 'read_write' }]
  }]);
  const update = vi.fn(memory.update);
  const metadata = new NamespaceManagementState({ list: memory.list, create: memory.create, update });
  await metadata.load();
  await state.load();
  state.stageAccess(research, 'none');
  metadata.beginEdit(research);
  metadata.changeDescription('Updated');
  await metadata.save();
  expect(patch).not.toHaveBeenCalled();
  patch.mockRejectedValueOnce(new HttpError(409, 'Stale revision', {}));
  await state.savePermissions();
  expect(state.permissionError).toContain('Namespace access changed');
  expect(state.hasUnsavedChanges).toBe(true);
  expect(state.canSavePermissions).toBe(false);
  await state.savePermissions();
  expect(patch).toHaveBeenCalledExactlyOnceWith(recipient, {
    operation: 'set_namespace_access', resource: { kind: 'filesystem_namespace', namespace_id: research }, access: 'none', expected_revision: 3
  }, expect.any(AbortSignal));
  expect(update).toHaveBeenCalledExactlyOnceWith(research, {
    name: row.name, description: 'Updated', expected_revision: 3, expected_root_revision: 5
  });
  expect(await memory.list()).toMatchObject([{
    description: 'Updated', revision: 4, groups: [{ group_id: recipient.group_id, access: 'read' }, { group_id: 'Other', access: 'read_write' }]
  }]);
});

test('a failed refresh after a successful patch reports the commit without replaying it', async (): Promise<void> => {
  const { state, patch, read, view } = fixture();
  await state.load();
  state.stageAccess(archives, 'read');
  read.mockRejectedValueOnce(new HttpError(503, 'Unavailable', {}));
  await state.savePermissions();
  expect(state.error).toBe('Permissions were saved. Could not load shared namespaces.');
  expect(state.permissionError).toBe('');
  expect(state.hasUnsavedChanges).toBe(false);
  expect(state.canAssignAccess).toBe(false);
  await state.savePermissions();
  expect(read).toHaveBeenCalledTimes(2);
  const [row, other] = view.namespaces;
  read.mockResolvedValueOnce({ ...view, namespaces: [row, { ...other, direct: 'read', revision: 8 }] });
  await state.load();
  expect(state.namespaces[1].direct).toBe('read');
  expect(state.error).toBe('');
  expect(patch).toHaveBeenCalledTimes(1);
});

test.each(['read', 'patch'])('stale %s requires a new selection instead of resolving by name', async (operation): Promise<void> => {
  const { state, read, patch } = fixture();
  if (operation === 'read') read.mockRejectedValueOnce(new HttpError(404, 'Missing', {}));
  else patch.mockRejectedValueOnce(new HttpError(409, 'Conflict', { detail: { code: 'group_instance_changed' } }));
  await state.load();
  state.stageAccess(research, 'none');
  await state.savePermissions();
  expect(state.error).toContain('Group identity changed');
  expect(state.namespaces).toEqual([]);
  expect(state.hasUnsavedChanges).toBe(false);
  expect(state.canAssignAccess).toBe(false);
  state.requestReload();
  await state.load();
  expect(read).toHaveBeenCalledExactlyOnceWith(recipient, expect.any(AbortSignal));
  expect(patch).toHaveBeenCalledTimes(operation === 'read' ? 0 : 1);
});

test('a read-only view exposes current access but cannot stage or save a change', async (): Promise<void> => {
  const { state, read, patch, view } = fixture();
  read.mockResolvedValueOnce({ ...view, can_edit: false });
  await state.load();
  state.stageAccess(research, 'none');
  await state.savePermissions();
  expect(state.namespaces[0].direct).toBe('read');
  expect(state.hasUnsavedChanges).toBe(false);
  expect(patch).not.toHaveBeenCalled();
});

test('loss of authorization clears drafts and stops queued changes', async (): Promise<void> => {
  const { state, patch } = fixture();
  await state.load();
  state.stageAccess(research, 'none');
  state.stageAccess(archives, 'read');
  patch.mockRejectedValueOnce(new HttpError(403, 'Denied', {}));
  await state.savePermissions();
  expect(state.error).toBe('Access lost. Remaining changes were not saved.');
  expect(state.namespaces).toEqual([]);
  expect(state.hasUnsavedChanges).toBe(false);
  expect(patch).toHaveBeenCalledTimes(1);
});

test('disposal fences an obsolete read even when the response arrives after cancellation', async (): Promise<void> => {
  const { state, read, view } = fixture();
  const pending = Promise.withResolvers<GroupFilesystemView>();
  read.mockReturnValueOnce(pending.promise);
  const loading = state.load();
  state.dispose();
  pending.resolve(view);
  await loading;
  expect(state.namespaces).toEqual([]);
  expect(state.canAssignAccess).toBe(false);
});

test('pending saves block edits and duplication and disposal stops queued patches and refresh', async (): Promise<void> => {
  const { state, patch, read } = fixture();
  await state.load();
  state.stageAccess(research, 'none');
  state.stageAccess(archives, 'read');
  const pending = Promise.withResolvers<void>();
  patch.mockReturnValueOnce(pending.promise);
  const saving = state.savePermissions();
  state.stageAccess(archives, 'read_write');
  expect(state.namespaces[1].direct).toBe('read');
  await state.savePermissions();
  state.requestReload();
  expect(state.reloadConfirmation).toBe(false);
  state.dispose();
  pending.resolve();
  await saving;
  expect(patch).toHaveBeenCalledTimes(1);
  expect(read).toHaveBeenCalledTimes(1);
  expect(state.hasUnsavedChanges).toBe(false);
});
