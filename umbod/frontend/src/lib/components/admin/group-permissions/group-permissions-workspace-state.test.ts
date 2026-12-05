import { describe, expect, it, vi } from 'vitest';
import { InMemoryNamespaceAdministration } from '../../../../../tests/support/filesystem/in-memory-namespace-administration';
import { deferred } from '#lib/files/fixtures.test-support.js';
import type { SharedNamespace } from '#lib/admin/filesystem/domain/namespaces.js';
import { createWorkspace } from './workspace.test-support';
import { GroupPermissionsRouteState } from './group-permissions-route-state.svelte';

describe('persistent group permissions state', (): void => {
  it('loads connectors once and retains drafts across namespace tab activation', async (): Promise<void> => {
    const { state, detail, targets } = createWorkspace();
    state.activate('connectors');
    await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
    state.connectors!.setConnectorPermission('reports', true);
    state.activate('filesystem');
    state.activate('connectors');
    expect(state.connectors?.hasUnsavedChanges).toBe(true);
    expect(detail).toHaveBeenCalledTimes(1);
    expect(targets).toHaveBeenCalledTimes(1);
    state.dispose();
  });

  it('retains group selection across namespace tab activation', async (): Promise<void> => {
    const { state } = createWorkspace();
    state.activate('filesystem');
    state.requestSelection('b');
    state.activate('connectors');
    await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
    expect(state.connectors?.selectedGroupId).toBe('b');
    state.dispose();
  });

  it('loads only the requested group when a valid link changes the active editor', async (): Promise<void> => {
    const { state, detail, writeSelectedGroup } = createWorkspace();
    try {
      state.activate('filesystem');
      state.activate('connectors', 'b');
      await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
      expect(state.selectedGroupId).toBe('b');
      expect(detail).toHaveBeenCalledExactlyOnceWith('b', expect.any(AbortSignal));
      expect(writeSelectedGroup).not.toHaveBeenCalled();
    } finally {
      state.dispose();
    }
  });

  it.each([null, 'unknown'])('restores the same default for in-place and fresh navigation with group %s', (requestedGroupId): void => {
    const retained = createWorkspace();
    const fresh = createWorkspace();
    try {
      retained.state.activate('filesystem', 'b');
      expect(retained.state.selectedGroupId).toBe('b');
      retained.state.activate('filesystem', requestedGroupId);
      fresh.state.activate('filesystem', requestedGroupId);
      expect(retained.state.selectedGroupId).toBe('a');
      expect(retained.state.selectedGroupId).toBe(fresh.state.selectedGroupId);
    } finally {
      retained.state.dispose();
      fresh.state.dispose();
    }
  });

  it('writes the latest user selection even before the preceding URL change is observed', (): void => {
    const { state, writeSelectedGroup } = createWorkspace();
    try {
      state.activate('filesystem', 'a');
      state.requestSelection('b');
      state.requestSelection('a');
      expect(writeSelectedGroup.mock.calls).toEqual([['b'], ['a']]);
      expect(state.selectedGroupId).toBe('a');
    } finally {
      state.dispose();
    }
  });

  it('keeps the current URL group while a stale link prompts to discard an existing draft', async (): Promise<void> => {
    const { state, save, writeSelectedGroup } = createWorkspace();
    try {
      state.activate('connectors');
      await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
      state.connectors!.setConnectorPermission('reports', true);
      state.activate('filesystem', 'b');
      expect(state.pendingSelection).toBe('b');
      expect(state.selectedGroupId).toBe('a');
      expect(writeSelectedGroup).toHaveBeenLastCalledWith('a');
      state.resolveSelection('cancel');
      expect(state.connectors?.hasUnsavedChanges).toBe(true);
      state.activate('connectors', 'b');
      state.resolveSelection('discard');
      expect(state.selectedGroupId).toBe('b');
      expect(writeSelectedGroup).toHaveBeenLastCalledWith('b');
      expect(save).not.toHaveBeenCalled();
    } finally {
      state.dispose();
    }
  });

  it('guards group changes against hidden connector drafts and supports cancel or discard', async (): Promise<void> => {
    const { state } = createWorkspace();
    state.activate('connectors');
    await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
    state.connectors!.setConnectorPermission('reports', true);
    state.activate('filesystem');
    state.requestSelection('b');
    expect(state.pendingSelection).toBe('b');
    expect(state.selectedGroupId).toBe('a');
    state.resolveSelection('cancel');
    expect(state.pendingSelection).toBeNull();
    expect(state.connectors?.hasUnsavedChanges).toBe(true);
    state.requestSelection('b');
    state.resolveSelection('discard');
    expect(state.selectedGroupId).toBe('b');
    expect(state.connectors?.hasUnsavedChanges).toBe(false);
    state.dispose();
  });

  it('loads namespaces lazily once and retains hidden drafts with cancel and discard protection for both domains', async (): Promise<void> => {
    const api = new InMemoryNamespaceAdministration([], ['a', 'b']);
    const entry = await api.create({ name: 'Research', groups: [] });
    const list = vi.spyOn(api, 'list');
    const { state } = createWorkspace(undefined, api);
    expect(list).not.toHaveBeenCalled();
    state.activate('filesystem');
    await state.namespaces.ensureLoaded();
    await vi.waitFor(() => expect(state.namespaces.busy).toBe(false));
    state.namespaces.stageAccess(entry.id, 'read');
    state.activate('connectors');
    await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
    state.connectors!.setConnectorPermission('reports', true);
    state.activate('filesystem');
    expect(list).toHaveBeenCalledTimes(1);
    expect(state.namespaces.access(entry.id)).toBe('read');
    state.activate('connectors');
    state.requestSelection('b');
    expect(state.pendingSelection).toBe('b');
    state.resolveSelection('cancel');
    expect(state.selectedGroupId).toBe('a');
    expect(state.namespaces.hasUnsavedChanges).toBe(true);
    expect(state.connectors?.hasUnsavedChanges).toBe(true);
    state.requestSelection('b');
    state.resolveSelection('discard');
    expect(state.selectedGroupId).toBe('b');
    expect(state.namespaces.hasUnsavedChanges).toBe(false);
    expect(state.connectors?.hasUnsavedChanges).toBe(false);
    state.dispose();
  });

  it('blocks group switches while namespace permissions or metadata are saving and while the metadata editor is open', async (): Promise<void> => {
    const api = new InMemoryNamespaceAdministration([], ['a', 'b']);
    const entry = await api.create({ name: 'Research', groups: [] });
    const { state } = createWorkspace(undefined, api);
    await state.namespaces.ensureLoaded();
    const pending = deferred<SharedNamespace>();
    vi.spyOn(api, 'update').mockReturnValueOnce(pending.promise);
    state.namespaces.stageAccess(entry.id, 'read');
    const saving = state.namespaces.savePermissions();
    state.requestSelection('b');
    expect(state.selectedGroupId).toBe('a');
    expect(state.pendingSelection).toBeNull();
    pending.resolve({ ...entry, revision: 2, groups: [{ group_id: 'a', access: 'read' }] });
    await saving;
    state.namespaces.beginEdit(entry.id);
    state.requestSelection('b');
    expect(state.selectedGroupId).toBe('a');
    const metadata = deferred<SharedNamespace>();
    vi.spyOn(api, 'update').mockReturnValueOnce(metadata.promise);
    const writing = state.namespaces.save();
    state.requestSelection('b');
    expect(state.selectedGroupId).toBe('a');
    metadata.resolve({ ...entry, revision: 3, groups: [{ group_id: 'a', access: 'read' }] });
    await writing;
    state.requestSelection('b');
    expect(state.selectedGroupId).toBe('b');
    state.dispose();
  });

  it('observes identity before lazy namespace activation and clears drafts on replacement', async (): Promise<void> => {
    const api = new InMemoryNamespaceAdministration([], ['a', 'b']);
    const entry = await api.create({ name: 'Research', groups: [] });
    const { state } = createWorkspace(undefined, api);
    state.namespaces.observeAccountIdentity({ kind: 'hidden' });
    await state.namespaces.ensureLoaded();
    state.namespaces.stageAccess(entry.id, 'read');
    const { resolveWorkspaceAccess } = await import('#lib/workspace/admin-access.js');
    const { InMemoryWorkspaceApi } = await import('#lib/workspace/in-memory-api.test-support.js');
    const identity = await resolveWorkspaceAccess(new InMemoryWorkspaceApi({ identity_key: 'replacement', user: { id: 'replacement', name: 'Administrator', email: null, picture: null }, capabilities: { administration: true } }));
    state.namespaces.observeAccountIdentity(identity.accountIdentity);
    expect(state.namespaces.hasUnsavedChanges).toBe(false);
    await vi.waitFor(() => expect(state.namespaces.busy).toBe(false));
    expect(state.namespaces.access(entry.id)).toBe('none');
    state.dispose();
  });

  it('does not invent group registrations from legacy root grants', (): void => {
    const { state, detail } = createWorkspace();
    state.requestSelection('orphan');
    expect(state.selectedGroupId).toBe('a');
    expect(state.groupEntries.map((group) => group.group_id)).toEqual(['a', 'b']);
    expect(detail).not.toHaveBeenCalled();
    state.dispose();
  });

  it('ignores activation after disposal', (): void => {
    const { state, detail } = createWorkspace();
    state.dispose();
    state.activate('connectors');
    expect(state.connectors).toBeNull();
    expect(detail).not.toHaveBeenCalled();
  });
});

describe('group permissions state without the filesystem', (): void => {
  it('never requests shared namespaces when the filesystem address is opened', async (): Promise<void> => {
    const namespaces = new InMemoryNamespaceAdministration([], ['a', 'b']);
    const list = vi.spyOn(namespaces, 'list');
    const { state, detail } = createWorkspace(undefined, namespaces);
    const route = new GroupPermissionsRouteState(() => new URL('https://umbod.test/admin/access/permissions/filesystem?group=b'), () => false);
    try {
      state.activate(route.activeTab, route.requestedGroupId);
      await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
      state.requestSelection('a');
      await vi.waitFor(() => expect(detail).toHaveBeenCalledTimes(2));
      expect(state.connectors?.selectedGroupId).toBe('a');
      expect(list).not.toHaveBeenCalled();
    } finally {
      state.dispose();
    }
  });
});
