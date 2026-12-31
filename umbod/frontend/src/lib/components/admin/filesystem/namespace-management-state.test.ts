import { resolveWorkspaceAccess } from '#lib/workspace/admin-access.js';
import { InMemoryWorkspaceApi } from '#lib/workspace/in-memory-api.test-support.js';
import { describe, expect, test, vi } from 'vitest';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { InMemoryNamespaceAdministration } from '../../../../../tests/support/filesystem/in-memory-namespace-administration';
import type { NamespaceAdministration } from '#lib/admin/filesystem/namespaces-port.js';
import type { SharedNamespace } from '#lib/admin/filesystem/domain/namespaces.js';
import { NamespaceManagementState } from './namespace-management-state.svelte';

type Fixture = {
  memory: InMemoryNamespaceAdministration;
  api: NamespaceAdministration;
  state: NamespaceManagementState;
  initial: SharedNamespace;
};

async function createFixture(): Promise<Fixture> {
  const memory = new InMemoryNamespaceAdministration([]);
  const initial = memory.seed({ name: 'Research', groups: [{ group_id: 'readers', access: 'read' }, { group_id: 'writers', access: 'read_write' }] });
  const api: NamespaceAdministration = { list: memory.list, create: memory.create, update: memory.update };
  const state = new NamespaceManagementState(api);
  await state.load();
  return { memory, api, state, initial };
}

describe('shared namespace name management', () => {
  test.each(['', 'What to read\nAnd when'])('creates optional descriptions independently of group selection: %s', async (description): Promise<void> => {
    const { state, api, memory } = await createFixture();
    const create = vi.fn(memory.create);
    api.create = create;
    state.beginCreate();
    state.changeName('Described');
    state.changeDescription(description);
    await state.save();
    expect(create).toHaveBeenCalledExactlyOnceWith({ name: 'Described', ...(description ? { description } : {}) });
    expect(state.namespaces.find((entry) => entry.name === 'Described')?.description).toBe(description);
    expect(state.description).toBe('');
    state.changeDescription('Ignored');
    expect(state.description).toBe('');
    state.dispose();
  });

  test('populates, edits and clears descriptions with the selected root revision', async (): Promise<void> => {
    const { state, initial, api, memory } = await createFixture();
    const update = vi.fn(memory.update);
    api.update = update;
    state.beginEdit(initial.id);
    expect(state.description).toBe(initial.description);
    state.changeDescription('Read first');
    await state.save();
    state.beginEdit(initial.id);
    expect(state.description).toBe('Read first');
    state.changeDescription('');
    await state.save();
    expect(update).toHaveBeenLastCalledWith(initial.id, { name: initial.name, description: '', expected_revision: 2, expected_root_revision: 2 });
    expect(state.namespaces[0]).toMatchObject({ description: '', root_revision: 3 });
    state.beginEdit(initial.id);
    state.changeDescription('Discard');
    state.closeEditor();
    expect(state.description).toBe('');
    state.dispose();
  });

  test('refreshes both revision tokens without replacing name or description drafts', async (): Promise<void> => {
    const { state, initial, api } = await createFixture();
    state.beginEdit(initial.id);
    state.changeName('Draft name');
    state.changeDescription('Draft description');
    const concurrent = { ...initial, description: 'Concurrent root edit', root_revision: 4, revision: 3, groups: [{ group_id: 'writers', access: 'read' as const }] };
    const memory = new InMemoryNamespaceAdministration([concurrent]);
    api.list = memory.list;
    api.update = memory.update;
    await state.save();
    expect(state.conflict).toBe(true);
    await state.refreshConflict();
    expect(state.name).toBe('Draft name');
    expect(state.description).toBe('Draft description');
    await state.save();
    expect(state.namespaces).toMatchObject([{ name: 'Draft name', description: 'Draft description', revision: 4, root_revision: 5, groups: concurrent.groups }]);
    state.dispose();
  });

  test('root-only revision conflicts retain the local description', async (): Promise<void> => {
    const { state, initial, api } = await createFixture();
    state.beginEdit(initial.id);
    state.changeDescription('Local');
    const memory = new InMemoryNamespaceAdministration([{ ...initial, description: 'Root edit', root_revision: 2 }]);
    api.update = memory.update;
    api.list = memory.list;
    await state.save();
    expect(state.conflict).toBe(true);
    expect(state.description).toBe('Local');
    await state.refreshConflict();
    await state.save();
    expect(state.namespaces[0]).toMatchObject({ description: 'Local', root_revision: 3 });
    state.dispose();
  });

  test('starts and loads closed without a draft and ignores closed-editor changes', async (): Promise<void> => {
    const memory = new InMemoryNamespaceAdministration([]);
    const state = new NamespaceManagementState(memory);
    expect(state.editorOpen).toBe(false);
    expect(state.canSave).toBe(false);
    await memory.create({ name: 'Research' });
    await state.load();
    state.changeName('Ignored');
    await state.save();
    expect(state.editorOpen).toBe(false);
    expect(state.selected).toBeNull();
    expect(state.name).toBe('');
    expect(state.canSave).toBe(false);
    expect(state.namespaces).toMatchObject([{ name: 'Research', groups: [] }]);
    state.dispose();
  });

  test('opens only valid entries and cancels edits without writing', async (): Promise<void> => {
    const { state, initial, memory } = await createFixture();
    state.beginEdit('unknown');
    expect(state.editorOpen).toBe(false);
    state.beginEdit(initial.id);
    expect(state.editorOpen).toBe(true);
    expect(state.selected).toBe(initial.id);
    expect(state.name).toBe('Research');
    state.changeName('Unwritten');
    state.beginEdit('unknown');
    expect(state.name).toBe('Unwritten');
    state.closeEditor();
    expect(state.editorOpen).toBe(false);
    expect(state.selected).toBeNull();
    expect(state.name).toBe('');
    expect(state.canSave).toBe(false);
    expect(await memory.list()).toEqual([initial]);
    state.beginEdit(initial.id);
    expect(state.name).toBe('Research');
    state.beginCreate();
    expect(state.editorOpen).toBe(true);
    expect(state.selected).toBeNull();
    expect(state.name).toBe('');
    expect(state.canSave).toBe(false);
    state.dispose();
  });

  test('creates name-only namespaces with empty grants', async (): Promise<void> => {
    const { state, api, memory, initial } = await createFixture();
    const create = vi.fn(memory.create);
    api.create = create;
    state.beginCreate();
    state.changeName('');
    expect(state.canSave).toBe(false);
    state.changeName('Archives');
    expect(state.canSave).toBe(true);
    await state.save();
    expect(create).toHaveBeenCalledExactlyOnceWith({ name: 'Archives' });
    expect(state.namespaces).toMatchObject([{ name: 'Archives', groups: [] }, initial]);
    expect(state.editorOpen).toBe(false);
    expect(state.selected).toBeNull();
    expect(state.name).toBe('');
    expect(state.canSave).toBe(false);
    state.dispose();
  });

  test('rename preserves every grant and reconciles the authoritative namespace', async (): Promise<void> => {
    const { state, initial, api, memory } = await createFixture();
    const update = vi.fn(memory.update);
    api.update = update;
    state.beginEdit(initial.id);
    state.changeName('Archives');
    await state.save();
    expect(update).toHaveBeenCalledExactlyOnceWith(initial.id, { name: 'Archives', description: '', expected_revision: 1, expected_root_revision: 1 });
    expect(state.namespaces).toEqual([{ ...initial, name: 'Archives', revision: 2 }]);
    expect(state.editorOpen).toBe(false);
    expect(state.name).toBe('');
    state.dispose();
  });

  test('pending name saves block duplicates, cancellation and replacement', async (): Promise<void> => {
    const { state, initial, api, memory } = await createFixture();
    const pending = Promise.withResolvers<SharedNamespace>();
    const create = vi.fn(() => pending.promise);
    const update = vi.fn(memory.update);
    api.create = create;
    api.update = update;
    state.beginCreate();
    state.changeName('Draft');
    const saving = state.save();
    expect(state.busy).toBe(true);
    expect(state.canSave).toBe(false);
    await state.save();
    state.closeEditor();
    state.beginCreate();
    state.beginEdit(initial.id);
    state.changeName('Ignored');
    expect(create).toHaveBeenCalledExactlyOnceWith({ name: 'Draft' });
    expect(update).not.toHaveBeenCalled();
    expect(state.editorOpen).toBe(true);
    expect(state.selected).toBeNull();
    expect(state.name).toBe('Draft');
    const authoritative = await memory.create({ name: 'Authoritative' });
    pending.resolve(authoritative);
    await saving;
    expect(state.namespaces).toEqual([authoritative, initial]);
    expect(state.busy).toBe(false);
    expect(state.editorOpen).toBe(false);
    expect(state.name).toBe('');
    state.dispose();
  });

  test.each(['create', 'update'] as const)('%s failures retain the open name draft and cancellation clears the error', async (operation): Promise<void> => {
    const { state, initial, api, memory } = await createFixture();
    if (operation === 'create') api.create = vi.fn(memory.create).mockRejectedValueOnce(new Error('Unavailable'));
    else api.update = vi.fn(memory.update).mockRejectedValueOnce(new Error('Unavailable'));
    if (operation === 'create') state.beginCreate();
    else state.beginEdit(initial.id);
    state.changeName('My draft');
    await state.save();
    expect(state.editorOpen).toBe(true);
    expect(state.name).toBe('My draft');
    expect(state.error).toBe('Could not save shared namespace.');
    expect(state.conflict).toBe(false);
    expect(state.canSave).toBe(true);
    expect(await memory.list()).toEqual([initial]);
    state.closeEditor();
    expect(state.editorOpen).toBe(false);
    expect(state.name).toBe('');
    expect(state.error).toBe('');
    state.dispose();
  });

  test('rename conflict blocks further writes until an explicit refresh and retry', async (): Promise<void> => {
    const { state, initial, memory } = await createFixture();
    state.beginEdit(initial.id);
    state.changeName('My draft');
    const concurrent = await memory.update(initial.id, { expected_revision: 1, name: 'Concurrent' });
    await state.save();
    expect(state.conflict).toBe(true);
    expect(state.editorOpen).toBe(true);
    expect(state.canSave).toBe(false);
    expect(state.name).toBe('My draft');
    await state.save();
    expect(await memory.list()).toEqual([concurrent]);
    await state.refreshConflict();
    expect(state.editorOpen).toBe(true);
    expect(state.canSave).toBe(true);
    expect(state.name).toBe('My draft');
    expect(state.error).toBe('');
    expect(state.namespaces).toEqual([concurrent]);
    await state.save();
    expect(await memory.list()).toEqual([{ ...concurrent, revision: 3, name: 'My draft' }]);
    expect(state.editorOpen).toBe(false);
    expect(state.conflict).toBe(false);
    state.dispose();
  });

  test('refresh failures retain the conflicted draft and pending refresh blocks cancellation', async (): Promise<void> => {
    const { state, api, initial, memory } = await createFixture();
    state.beginEdit(initial.id);
    state.changeName('Local draft');
    await memory.update(initial.id, { expected_revision: 1, name: 'Concurrent' });
    await state.save();
    api.list = async (): Promise<SharedNamespace[]> => { throw new Error('Unavailable'); };
    await state.refreshConflict();
    expect(state.editorOpen).toBe(true);
    expect(state.conflict).toBe(true);
    expect(state.name).toBe('Local draft');
    expect(state.error).toBe('Could not refresh shared namespaces.');
    const pending = Promise.withResolvers<SharedNamespace[]>();
    api.list = () => pending.promise;
    const refreshing = state.refreshConflict();
    state.closeEditor();
    state.changeName('Ignored');
    expect(state.editorOpen).toBe(true);
    expect(state.busy).toBe(true);
    expect(state.name).toBe('Local draft');
    pending.resolve(await memory.list());
    await refreshing;
    expect(state.name).toBe('Local draft');
    expect(state.canSave).toBe(true);
    state.dispose();
  });

  test('beginCreate clears rename conflict and its error', async (): Promise<void> => {
    const { state, initial, memory } = await createFixture();
    state.beginEdit(initial.id);
    await memory.update(initial.id, { expected_revision: 1, name: 'Concurrent' });
    await state.save();
    expect(state.conflict).toBe(true);
    state.beginCreate();
    expect(state.editorOpen).toBe(true);
    expect(state.selected).toBeNull();
    expect(state.name).toBe('');
    expect(state.conflict).toBe(false);
    expect(state.error).toBe('');
    state.dispose();
  });
});

describe('shared namespace operation lifetimes', () => {
  test('load closes the editor, blocks operations while pending and reports load failures outside it', async (): Promise<void> => {
    const { state, api, initial } = await createFixture();
    const pending = Promise.withResolvers<SharedNamespace[]>();
    api.list = () => pending.promise;
    state.beginEdit(initial.id);
    state.changeName('Discarded');
    const loading = state.load();
    expect(state.editorOpen).toBe(false);
    expect(state.name).toBe('');
    expect(state.busy).toBe(true);
    state.beginCreate();
    state.beginEdit(initial.id);
    expect(state.editorOpen).toBe(false);
    pending.reject(new Error('Unavailable'));
    await loading;
    expect(state.busy).toBe(false);
    expect(state.error).toBe('Could not load shared namespaces.');
    state.beginCreate();
    expect(state.error).toBe('');
    state.dispose();
  });

  test('newer loads fence obsolete inventory and revision-refresh responses', async (): Promise<void> => {
    const { state, api, memory, initial } = await createFixture();
    const stale = Promise.withResolvers<SharedNamespace[]>();
    api.list = () => stale.promise;
    const first = state.load();
    api.list = memory.list;
    await state.load();
    stale.resolve([]);
    await first;
    expect(state.namespaces).toEqual([initial]);
    state.beginEdit(initial.id);
    state.changeName('Draft');
    const concurrent = await memory.update(initial.id, { name: 'Concurrent', expected_revision: 1 });
    await state.save();
    const refresh = Promise.withResolvers<SharedNamespace[]>();
    api.list = () => refresh.promise;
    const refreshing = state.refreshConflict();
    api.list = memory.list;
    await state.load();
    refresh.resolve([initial]);
    await refreshing;
    expect(state.namespaces).toEqual([concurrent]);
    expect(state.editorOpen).toBe(false);
    expect(state.name).toBe('');
    expect(state.conflict).toBe(false);
    state.dispose();
  });

  test('identity replacement fences obsolete metadata saves without altering the new draft', async (): Promise<void> => {
    const { state, api, initial } = await createFixture();
    const user = { id: 'same-subject', name: 'Administrator', email: null, picture: null };
    const accountA = await resolveWorkspaceAccess(new InMemoryWorkspaceApi({ identity_key: 'opaque-key-a', user, capabilities: { administration: true } }));
    const accountB = await resolveWorkspaceAccess(new InMemoryWorkspaceApi({ identity_key: 'opaque-key-b', user, capabilities: { administration: true } }));
    state.observeAccountIdentity(accountA.accountIdentity);
    const pending = Promise.withResolvers<SharedNamespace>();
    api.update = () => pending.promise;
    state.beginEdit(initial.id);
    state.changeName('Old draft');
    state.changeDescription('Old description');
    const saving = state.save();
    api.list = async (): Promise<SharedNamespace[]> => [];
    state.observeAccountIdentity(accountB.accountIdentity);
    expect(state.editorOpen).toBe(false);
    expect(state.name).toBe('');
    expect(state.namespaces).toEqual([]);
    await vi.waitFor(() => expect(state.busy).toBe(false));
    state.beginCreate();
    state.changeName('Current draft');
    state.changeDescription('Current description');
    pending.resolve({ ...initial, name: 'Obsolete', revision: 2 });
    await saving;
    expect(state.namespaces).toEqual([]);
    expect(state.editorOpen).toBe(true);
    expect(state.name).toBe('Current draft');
    expect(state.description).toBe('Current description');
    state.dispose();
  });

  test('reload and disposal fence obsolete metadata saves and prevent further work', async (): Promise<void> => {
    const { state, api, initial, memory } = await createFixture();
    const pending = Promise.withResolvers<SharedNamespace>();
    api.update = () => pending.promise;
    state.beginEdit(initial.id);
    const saving = state.save();
    await state.load();
    pending.resolve({ ...initial, name: 'Obsolete', revision: 2 });
    await saving;
    expect(state.namespaces).toEqual([initial]);
    expect(state.editorOpen).toBe(false);
    const disposedPending = Promise.withResolvers<SharedNamespace>();
    api.update = () => disposedPending.promise;
    state.beginEdit(initial.id);
    const disposedSaving = state.save();
    state.dispose();
    state.beginCreate();
    state.beginEdit(initial.id);
    state.changeName('Ignored');
    state.changeDescription('Ignored description');
    api.update = vi.fn(memory.update);
    await state.load();
    await state.save();
    disposedPending.reject(new HttpError(409, 'Obsolete conflict', {}));
    await disposedSaving;
    expect(api.update).not.toHaveBeenCalled();
    expect(state.namespaces).toEqual([]);
    expect(state.editorOpen).toBe(false);
    expect(state.name).toBe('');
    expect(state.error).toBe('');
    expect(state.conflict).toBe(false);
    expect(state.canSave).toBe(false);
    expect(state.description).toBe('');
    expect(state.busy).toBe(false);
  });
});
