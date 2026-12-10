import { describe, expect, it, vi } from 'vitest';
import { InMemoryNamespaceAdministration } from '../../../../../tests/support/filesystem/in-memory-namespace-administration';
import type { SharedNamespace } from '#lib/admin/filesystem/domain/namespaces.js';
import type { GroupSkillCatalogue } from '#lib/admin/skill-grants/port.js';
import { createWorkspace } from './workspace.test-support';

describe('persistent group permissions state', (): void => {
  it('only reads Skills when active and preserves the connector draft and group guard', async (): Promise<void> => {
    const { state, listSkills } = createWorkspace();
    try {
      state.activate('connectors', 'a');
      await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
      expect(listSkills).not.toHaveBeenCalled();
      state.connectors!.setConnectorPermission('reports', true);
      state.activate('skills', 'a');
      expect(listSkills).toHaveBeenCalledExactlyOnceWith('a', expect.any(AbortSignal));
      state.requestSelection('b');
      expect(state.pendingSelection).toBe('b');
      expect(listSkills).toHaveBeenCalledTimes(1);
      state.resolveSelection('cancel');
      expect(state.selectedGroupId).toBe('a');
      expect(state.connectors?.hasUnsavedChanges).toBe(true);
      state.requestSelection('b');
      state.resolveSelection('discard');
      expect(listSkills).toHaveBeenLastCalledWith('b', expect.any(AbortSignal));
      state.activate('filesystem', 'b');
      expect(listSkills).toHaveBeenCalledTimes(2);
    } finally {
      state.dispose();
    }
  });

  it('keeps unsaved skills across tabs and discards them only after a confirmed group switch', async (): Promise<void> => {
    const { state, listSkills } = createWorkspace();
    listSkills.mockResolvedValueOnce({
      group_id: 'a', groupInstance: 'instance-a',
      items: [{ source_id: '28e5381a-5e82-4caa-a404-67139d683335', source_label: 'Team skills', name: 'review', description: 'Review code.', granted: false }]
    });
    try {
      state.activate('skills', 'a');
      await vi.waitFor(() => expect(state.skills.view.kind).toBe('ready'));
      const view = state.skills.view;
      const skill = view.kind === 'ready' ? view.sources[0]?.skills[0] : undefined;
      if (!skill) throw new Error('Expected a published skill');
      state.skills.stageAccess('a', skill, true);
      state.activate('filesystem', 'a');
      state.requestSelection('b');
      expect(state.pendingSelection).toBe('b');
      state.resolveSelection('cancel');
      state.activate('skills', 'a');
      expect(listSkills).toHaveBeenCalledTimes(1);
      expect(state.skills.accessFor(skill)).toBe(true);
      state.requestSelection('b');
      state.resolveSelection('discard');
      expect(state.selectedGroupId).toBe('b');
      expect(state.skills.hasUnsavedChanges).toBe(false);
      expect(listSkills).toHaveBeenLastCalledWith('b', expect.any(AbortSignal));
    } finally {
      state.dispose();
    }
  });

  it('cannot show a late first-group response under the second group', async (): Promise<void> => {
    const { state, listSkills } = createWorkspace();
    const first = Promise.withResolvers<GroupSkillCatalogue>();
    const second = Promise.withResolvers<GroupSkillCatalogue>();
    listSkills.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    try {
      state.activate('skills', 'a');
      const firstSignal = listSkills.mock.calls[0]?.[1];
      state.requestSelection('b');
      expect(firstSignal?.aborted).toBe(true);
      expect(state.skills.view).toEqual({ kind: 'loading', groupId: 'b' });
      second.resolve({ group_id: 'b', groupInstance: null, items: [] });
      await second.promise;
      first.resolve({ group_id: 'a', groupInstance: null, items: [] });
      await first.promise;
      expect(state.skills.view).toEqual({ kind: 'ready', groupId: 'b', sources: [] });
      state.activate('connectors', 'b');
      expect(state.skills.view).toEqual({ kind: 'idle' });
      state.activate('skills', 'b');
      expect(listSkills).toHaveBeenCalledTimes(3);
    } finally {
      state.dispose();
    }
  });

  it('aborts and replaces the same-group read when the account changes', async (): Promise<void> => {
    const { state, listSkills } = createWorkspace();
    const previous = Promise.withResolvers<GroupSkillCatalogue>();
    listSkills.mockReturnValueOnce(previous.promise);
    try {
      state.observeAccountIdentity({ kind: 'hidden' });
      state.activate('skills', 'a');
      const oldSignal = listSkills.mock.calls[0]?.[1];
      state.observeAccountIdentity({ kind: 'visible', name: 'New admin', email: null, picture: null, hiddenValues: { id: 'opaque-new-admin' } });
      expect(oldSignal?.aborted).toBe(true);
      expect(listSkills).toHaveBeenCalledTimes(2);
      previous.resolve({
        group_id: 'a', groupInstance: null, items: [{ source_id: '28e5381a-5e82-4caa-a404-67139d683335', source_label: 'Old', name: 'old', description: 'Old session', granted: true }]
      });
      await previous.promise;
      expect(state.skills.view).toEqual({ kind: 'ready', groupId: 'a', sources: [] });
      state.activate('filesystem', 'a');
      state.observeAccountIdentity({ kind: 'hidden' });
      expect(listSkills).toHaveBeenCalledTimes(2);
    } finally {
      state.dispose();
    }
  });

  it('does not request published skills when no group is registered', (): void => {
    const { state, catalogue, listSkills } = createWorkspace();
    try {
      catalogue.splice(0);
      state.activate('skills');
      expect(state.selectedGroupId).toBeNull();
      expect(listSkills).not.toHaveBeenCalled();
    } finally {
      state.dispose();
    }
  });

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
    const pending = Promise.withResolvers<SharedNamespace>();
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
    const metadata = Promise.withResolvers<SharedNamespace>();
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
