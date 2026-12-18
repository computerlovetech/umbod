import { describe, expect, it, vi } from 'vitest';
import { AuthenticationRequiredError, HttpError, NetworkError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';
import type { SkillSource } from './domain/schemas.js';
import { storedGitHubAppConnection } from './github-app-connections.test-support.js';
import { deferred, githubDescriptor, InMemorySkillSources, storedSkillSource } from './in-memory.test-support.js';
import { interpretSkillSourceError } from './skill-source-state-errors.js';
import { SkillSourcesState } from './skill-sources-state.svelte.js';
import { interpretSkillSourceSyncError } from './skill-source-sync-errors.js';
import { InMemorySkillSourceSync } from './sync.test-support.js';

type Editor = Extract<SkillSourcesState['screen'], { kind: 'form' }>;

function editor(state: SkillSourcesState): Editor {
  const screen = state.screen;
  if (screen.kind !== 'form') throw new Error(`Expected an editor, received ${screen.kind}`);
  return screen;
}

function workspace(initial: readonly SkillSource[] = []): { api: InMemorySkillSources; state: SkillSourcesState } {
  const api = new InMemorySkillSources(initial);
  return { api, state: createState(api) };
}

function createState(api: InMemorySkillSources): SkillSourcesState {
  return new SkillSourcesState(api, interpretSkillSourceError, new InMemorySkillSourceSync(), interpretSkillSourceSyncError);
}

async function opened(): Promise<{ source: SkillSource; api: InMemorySkillSources; state: SkillSourcesState }> {
  const source = storedSkillSource();
  const { api, state } = workspace([source]);
  await state.refreshList();
  await state.open(source.id);
  return { source, api, state };
}

describe('Skill source administration state', (): void => {
  it.each(['validate', 'create', 'sync'] as const)('blocks the whole wizard without %s', async (missing): Promise<void> => {
    const { api, state } = workspace();
    const descriptor = githubDescriptor();
    vi.spyOn(api, 'listTypes').mockResolvedValue([{ ...descriptor, supported_operations: descriptor.supported_operations.filter((op) => op !== missing) }]);
    const validate = vi.spyOn(api, 'validate');
    const create = vi.spyOn(api, 'create');
    await state.refreshList();
    state.create();
    state.chooseSource('public');
    await state.saveAndPreview();
    expect(state.screen.kind).toBe('list');
    expect(validate).not.toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
  });

  it.each([
    { providers: [], source: storedSkillSource() },
    { providers: [githubDescriptor()], source: { type: 'unsupported' as const, provider: 'other', id: crypto.randomUUID(), configuration_version: 1, name: 'External' } }
  ])('blocks all direct actions on undiscovered or unsupported rows %#', async ({ providers, source }): Promise<void> => {
    const { api, state } = workspace();
    const { id } = source;
    vi.spyOn(api, 'listTypes').mockResolvedValue(providers);
    vi.spyOn(api, 'list').mockResolvedValue([source]);
    const read = vi.spyOn(api, 'get');
    const remove = vi.spyOn(api, 'delete');
    await state.refreshList();
    await state.open(id);
    state.openSync(id);
    state.requestDelete(id);
    await state.confirmDelete();
    expect(state.screen.kind).toBe('list');
    expect(state.sync.view.active).toBe(false);
    expect(read).not.toHaveBeenCalled();
    expect(remove).not.toHaveBeenCalled();
  });

  it('allows only deletion when other operations are absent', async (): Promise<void> => {
    const source = storedSkillSource();
    const { api, state } = workspace([source]);
    vi.spyOn(api, 'listTypes').mockResolvedValue([{ ...githubDescriptor(), supported_operations: ['delete'] }]);
    const read = vi.spyOn(api, 'get');
    await state.refreshList();
    await state.open(source.id);
    state.openSync(source.id);
    expect(read).not.toHaveBeenCalled();
    expect(state.screen.kind).toBe('list');
    state.requestDelete(source.id);
    expect(state.screen.kind).toBe('delete');
  });

  it('keeps sync and deletion available when configuration is incompatible', async (): Promise<void> => {
    const source = storedSkillSource();
    const { api, state } = workspace([source]);
    vi.spyOn(api, 'listTypes').mockResolvedValue([{ ...githubDescriptor(), compatibleConfiguration: false }]);
    await state.refreshList();
    state.create();
    await state.open(source.id);
    expect(state.screen.kind).toBe('list');
    state.openSync(source.id);
    expect(state.screen.kind).toBe('sync');
    await state.back();
    state.requestDelete(source.id);
    expect(state.screen.kind).toBe('delete');
  });

  it('keeps setup without replace but denies reconfiguration and deletion', async (): Promise<void> => {
    const { api, state } = workspace();
    vi.spyOn(api, 'listTypes').mockResolvedValue([{ ...githubDescriptor(), supported_operations: ['create', 'validate', 'sync'] }]);
    await state.refreshList();
    state.create();
    state.chooseSource('public');
    state.change('name', 'Team skills');
    state.change('repository_url', 'https://github.com/team/skills');
    await state.saveAndPreview();
    await state.configureSetup();
    expect(state.screen.kind).toBe('setup');
    await state.back();
    const [saved] = await api.list();
    state.requestDelete(saved.id);
    expect(state.screen.kind).toBe('list');
  });

  it('refreshes changed configuration on closing setup without replace support', async (): Promise<void> => {
    const api = new InMemorySkillSources([]);
    const sync = new InMemorySkillSourceSync();
    sync.status = { ...sync.status, configuration_version: 2 };
    const state = new SkillSourcesState(api, interpretSkillSourceError, sync, interpretSkillSourceSyncError);
    vi.spyOn(api, 'listTypes').mockResolvedValue([{ ...githubDescriptor(), supported_operations: ['create', 'validate', 'sync'] }]);
    await state.refreshList();
    state.create();
    state.chooseSource('public');
    state.change('name', 'Team skills');
    state.change('repository_url', 'https://github.com/team/skills');
    await state.saveAndPreview();
    const [row] = await api.list();
    const saved = await api.get(row.id);
    await api.replace(saved.id, { type: saved.type, config: saved.config, name: 'Updated', expected_configuration_version: 1 });
    await vi.waitFor(() => expect(state.sync.view.configurationChanged).toBe(true));
    await state.back();
    expect(state.inventory).toMatchObject({ items: [{ id: saved.id, revision: 2, draft: { name: 'Updated' } }] });
  });

  it('refreshes a stale source and requires a new deletion confirmation', async (): Promise<void> => {
    const source = storedSkillSource();
    const { api, state } = workspace([source]);
    const remove = vi.spyOn(api, 'delete');
    await state.refreshList();
    state.requestDelete(source.id);
    await api.replace(source.id, {
      type: source.type, name: 'Updated skills', config: source.config, expected_configuration_version: 1
    });

    await state.confirmDelete();
    expect(state.notice).toContain('changed');
    expect(state.screen.kind).toBe('list');
    expect(state.inventory).toMatchObject({ items: [{ id: source.id, revision: 2, draft: { name: 'Updated skills' } }] });
    await state.confirmDelete();
    expect(remove).toHaveBeenCalledExactlyOnceWith(source.id, { expected_configuration_version: 1 });
  });

  it('keeps an unconfirmed deletion visible until the inventory can be verified', async (): Promise<void> => {
    const source = storedSkillSource();
    const { api, state } = workspace([source]);
    const originalDelete = api.delete.bind(api);
    const remove = vi.spyOn(api, 'delete').mockImplementationOnce(async (id, command): Promise<void> => {
      await originalDelete(id, command);
      throw new NetworkError(new Error('Connection closed'));
    });
    await state.refreshList();
    state.requestDelete(source.id);

    await state.confirmDelete();
    expect(state.inventory).toMatchObject({ items: [{ id: source.id }] });
    expect(state.screen).toMatchObject({ kind: 'delete', uncertain: true });
    await state.confirmDelete();
    expect(remove).toHaveBeenCalledTimes(1);

    await state.verifyDeletion();
    expect(state.screen.kind).toBe('list');
    expect(state.inventory).toMatchObject({ items: [] });
    expect(state.notice).toBe('');
  });

  it('reconciles an already deleted source without claiming successful deletion', async (): Promise<void> => {
    const source = storedSkillSource();
    const { api, state } = workspace([source]);
    await state.refreshList();
    await api.delete(source.id, { expected_configuration_version: 1 });
    state.requestDelete(source.id);

    await state.confirmDelete();
    expect(state.notice).toContain('no longer exists');
    expect(state.screen.kind).toBe('list');
    expect(state.inventory).toMatchObject({ items: [] });
  });

  it('distinguishes loading, failed, and confirmed empty inventory, and requires a supported type to create', async (): Promise<void> => {
    const { api, state } = workspace();
    const types = vi.spyOn(api, 'listTypes').mockRejectedValueOnce(new HttpError(503, 'Unavailable', null));
    const list = vi.spyOn(api, 'list');
    const loading = state.refreshList();
    expect(state.inventory.kind).toBe('loading');
    expect(state.canCreate).toBe(false);
    await loading;
    expect(state.inventory.kind).toBe('failed');
    expect(list).not.toHaveBeenCalled();

    types.mockResolvedValueOnce([]);
    await state.refreshList();
    expect(state.inventory).toEqual({ kind: 'ready', providers: [], items: [] });
    expect(state.canCreate).toBe(false);
    const reopened = createState(api);
    await reopened.refreshList();
    expect(reopened.inventory).toEqual({ kind: 'ready', providers: [githubDescriptor()], items: [] });
    expect(reopened.canCreate).toBe(true);
  });

  it('creates a public source, shows the returned normalization and revision, and reopens its persisted configuration', async (): Promise<void> => {
    const { api, state } = workspace();
    const create = vi.spyOn(api, 'create');
    await state.refreshList();
    state.create();
    expect(state.screen.kind).toBe('source');
    state.chooseSource('public');
    expect(state.screen.kind).toBe('form');
    state.change('name', '  Team skills  ');
    state.change('repository_url', 'https://github.com/team/skills');
    await state.save();
    expect(create).not.toHaveBeenCalled();
    await state.validate();
    expect(state.canSave).toBe(true);
    expect(state.inventory).toMatchObject({ items: [] });
    state.change('ref', 'release');
    await state.save();
    expect(create).not.toHaveBeenCalled();
    state.change('ref', 'main');
    await state.validate();
    await state.save();
    expect(create).toHaveBeenCalledExactlyOnceWith({
      name: '  Team skills  ', type: 'github',
      config: { repository_url: 'https://github.com/team/skills', ref: 'main', directory: '.', access: { type: 'public' } }
    });
    const setup = state.screen;
    if (setup.kind !== 'setup') throw new Error('Expected the saved source');
    expect(setup).toMatchObject({ step: 'review', source: { revision: 1, draft: { name: 'Team skills' } } });
    expect(state.inventory).toMatchObject({ items: [{ id: setup.source.id, revision: 1, draft: { name: 'Team skills' } }] });

    const reopened = createState(api);
    await reopened.refreshList();
    await reopened.open(setup.source.id);
    expect(editor(reopened).draft).toEqual(setup.source.draft);
  });

  it('retains mode-specific drafts without saving or carrying connection choices and validation across source types', async (): Promise<void> => {
    const { api, state } = workspace();
    const create = vi.spyOn(api, 'create');
    const replacement = { ...storedGitHubAppConnection, id: 'replacement_app', repository_url: 'https://github.com/team/private-skills' };
    await state.refreshList();
    state.create();
    state.chooseSource('public');
    state.change('name', 'Public skills');
    state.change('repository_url', storedGitHubAppConnection.repository_url);
    state.changeAccess('github_app');
    state.change('connection_id', storedGitHubAppConnection.id);
    expect(editor(state).draft).toMatchObject({ access: 'public', connection_id: '' });
    await state.validate();
    expect(state.canSave).toBe(true);

    state.backSetup();
    state.chooseSource('github_app');
    state.configureConnection(storedGitHubAppConnection);
    expect(state.screen.kind).toBe('connection');
    state.chooseConnection(storedGitHubAppConnection);
    state.configureConnection(storedGitHubAppConnection);
    state.change('name', 'App skills');
    state.change('ref', 'release');
    await state.validate();
    expect(state.canSave).toBe(true);
    state.backSetup();
    state.chooseConnection(replacement);
    state.configureConnection(replacement);
    expect(editor(state).draft).toMatchObject({ name: 'App skills', ref: 'release', repository_url: replacement.repository_url, connection_id: replacement.id });
    expect(state.canSave).toBe(false);

    state.backSetup();
    state.backSetup();
    state.chooseSource('public');
    expect(editor(state).draft).toMatchObject({ name: 'Public skills', access: 'public', connection_id: '' });
    expect(state.canSave).toBe(false);
    state.backSetup();
    state.chooseSource('github_app');
    expect(state.screen).toMatchObject({ kind: 'connection', form: { draft: { name: 'App skills', ref: 'release', connection_id: '', repository_url: '' } } });
    expect(create).not.toHaveBeenCalled();
  });

  it('returns from review to the saved revision without creating a duplicate', async (): Promise<void> => {
    const { api, state } = workspace();
    const create = vi.spyOn(api, 'create');
    const replace = vi.spyOn(api, 'replace');
    await state.refreshList();
    state.create();
    state.chooseSource('public');
    state.change('name', 'Public skills');
    state.change('repository_url', 'https://github.com/team/skills');
    await state.saveAndPreview();
    const [saved] = await api.list();
    await state.configureSetup();
    expect(editor(state).target).toMatchObject({ kind: 'edit', id: saved?.id, revision: 1 });
    expect(state.canGoBackInSetup).toBe(false);
    state.change('ref', 'release');
    await state.saveAndPreview();
    expect(create).toHaveBeenCalledTimes(1);
    expect(replace).toHaveBeenCalledExactlyOnceWith(saved?.id, {
      name: 'Public skills', type: 'github', expected_configuration_version: 1,
      config: { repository_url: 'https://github.com/team/skills', ref: 'release', directory: '.', access: { type: 'public' } }
    });
  });

  it.each([
    [422, 'access_denied'], [422, 'ref_not_found'], [422, 'directory_not_found'],
    [422, 'unsupported_access'], [422, 'source_limit_exceeded'], [502, 'source_unavailable'],
    [503, 'upstream_rate_limited'], [504, 'upstream_timed_out']
  ] as const)('blocks create after repository check failure %s %s without losing Umbod access', async (status, code): Promise<void> => {
    const { api, state } = workspace();
    const validate = vi.spyOn(api, 'validate').mockRejectedValueOnce(new HttpError(status, 'Raw upstream text', { detail: { code } }));
    const create = vi.spyOn(api, 'create');
    await state.refreshList();
    state.create();
    state.chooseSource('public');
    state.change('name', 'Team skills');
    state.change('repository_url', 'https://github.com/team/skills');

    await state.validate();
    expect(state.access).toBeNull();
    expect(editor(state).feedback).toMatchObject({ kind: 'repository', operation: 'check', code });
    expect(state.canCheck).toBe(true);
    expect(state.canSave).toBe(false);
    await state.save();
    expect(create).not.toHaveBeenCalled();

    const retry = deferred<void>();
    validate.mockReturnValueOnce(retry.promise);
    const checking = state.validate();
    expect(editor(state).feedback.kind).toBe('none');
    expect(state.canSave).toBe(false);
    retry.resolve(undefined);
    await checking;
    expect(state.canSave).toBe(true);
  });

  it('preserves the draft, invalidates a successful check after a create rejection, and permits rechecking', async (): Promise<void> => {
    const { api, state } = workspace();
    const create = vi.spyOn(api, 'create').mockRejectedValueOnce(new HttpError(422, 'Denied', { detail: { code: 'access_denied' } }));
    await state.refreshList();
    state.create();
    state.chooseSource('public');
    state.change('name', 'Team skills');
    state.change('repository_url', 'https://github.com/team/skills');
    await state.validate();
    expect(state.canSave).toBe(true);

    const draft = editor(state).draft;
    await state.save();
    expect(editor(state)).toMatchObject({ draft, feedback: { kind: 'repository', operation: 'save', code: 'access_denied' } });
    expect(state.canCheck).toBe(true);
    expect(state.canSave).toBe(false);
    await state.save();
    expect(create).toHaveBeenCalledTimes(1);

    state.change('ref', 'release');
    expect(editor(state).feedback.kind).toBe('none');
    await state.validate();
    await state.save();
    expect(state.screen).toMatchObject({ kind: 'setup', step: 'review', source: { draft: { ref: 'release' } } });
  });

  it('retries an edit after a repository rejection without a separate check or reload', async (): Promise<void> => {
    const { api, state } = await opened();
    const recheck = vi.spyOn(api, 'validate');
    vi.spyOn(api, 'replace').mockRejectedValueOnce(new HttpError(504, 'Timeout', { detail: { code: 'upstream_timed_out' } }));
    state.change('ref', 'release');
    await state.save();
    expect(editor(state)).toMatchObject({ draft: { ref: 'release' }, feedback: { kind: 'repository', operation: 'save', code: 'upstream_timed_out' } });
    expect(state.canSave).toBe(true);
    expect(state.canReload).toBe(false);
    await state.save();
    expect(recheck).not.toHaveBeenCalled();
    expect(editor(state)).toMatchObject({ target: { revision: 2 }, draft: { ref: 'release' }, feedback: { kind: 'saved' } });
  });

  it('uses the server-returned revision again when normalization makes a save a no-op', async (): Promise<void> => {
    const { source, api, state } = await opened();
    const replace = vi.spyOn(api, 'replace');
    state.change('name', ` ${source.name} `);
    await state.save();
    expect(editor(state)).toMatchObject({ target: { revision: 1 }, draft: { name: source.name }, feedback: { kind: 'saved' } });
    state.change('ref', 'release');
    await state.save();
    expect(replace).toHaveBeenLastCalledWith(source.id, expect.objectContaining({ expected_configuration_version: 1 }));
    expect(editor(state).target).toMatchObject({ revision: 2 });
  });

  it('uses live detail rather than inventory to open, and preserves a conflicted draft until a successful explicit reload', async (): Promise<void> => {
    const source = storedSkillSource();
    const { api, state } = workspace([source]);
    const { id, name, type, config } = source;
    const definition = { name, type, config };
    await state.refreshList();
    await api.replace(id, { ...definition, expected_configuration_version: 1, name: 'Current name' });
    await state.open(id);
    expect(editor(state)).toMatchObject({ target: { revision: 2 }, draft: { name: 'Current name' } });
    await api.replace(id, { ...definition, expected_configuration_version: 2, name: 'Newer name' });
    const read = vi.spyOn(api, 'get');
    const replace = vi.spyOn(api, 'replace');
    state.change('ref', 'my-release');
    await state.save();
    expect(editor(state)).toMatchObject({ target: { revision: 2 }, draft: { ref: 'my-release' }, feedback: { kind: 'conflict' } });
    expect(state.canSave).toBe(false);
    expect(state.canReload).toBe(true);
    await state.save();
    expect(replace).toHaveBeenCalledTimes(1);
    expect(read).toHaveBeenCalledTimes(1);

    read.mockRejectedValueOnce(new NetworkError('failure'));
    await state.reload();
    expect(editor(state)).toMatchObject({ draft: { ref: 'my-release' }, feedback: { kind: 'conflict' }, reloadFailed: true });
    await state.reload();
    expect(editor(state)).toMatchObject({ target: { revision: 3 }, draft: { name: 'Newer name', ref: 'main' }, feedback: { kind: 'none' } });
    expect(state.inventory).toMatchObject({ items: [{ id, revision: 3, draft: { name: 'Newer name' } }] });
    state.change('ref', 'my-release');
    await state.save();
    expect(replace).toHaveBeenLastCalledWith(id, expect.objectContaining({ expected_configuration_version: 3 }));
  });

  it('maps structured validation paths to safe messages, keeps unmapped issues at form level, and retains edits', async (): Promise<void> => {
    const { api, state } = await opened();
    state.change('ref', 'bad ref');
    state.change('directory', '../bad');
    vi.spyOn(api, 'replace').mockRejectedValueOnce(new HttpError(422, 'raw text', { detail: {
      code: 'validation_error', issues: ['config.ref', 'body.github.config.directory', 'secret.unmapped'].map((path) => ({ path, code: 'raw text' }))
    } }));
    await state.save();
    const form = editor(state);
    expect(form.draft).toMatchObject({ ref: 'bad ref', directory: '../bad' });
    expect(form.feedback).toMatchObject({ kind: 'invalid', unmapped: true });
    expect(form.feedback).toHaveProperty('fields.ref', 'Enter a valid Git branch, tag, or commit.');
    state.change('ref', 'main');
    expect(editor(state).feedback).toHaveProperty('fields.directory', 'Enter a repository-relative directory, or . for the root.');
    expect(editor(state).feedback).not.toHaveProperty('fields.ref');
  });

  it('handles an outbound schema issue as validation and an inbound schema issue as an uncertain save', async (): Promise<void> => {
    const { api, state } = await opened();
    const replace = vi.spyOn(api, 'replace');
    const issue = { code: 'custom', path: ['config', 'repository_url'], message: 'raw backend detail' } as const;
    const issues = [{ ...issue, path: [...issue.path] }];
    replace.mockRejectedValueOnce(new SchemaValidationError('outbound', issues));
    await state.save();
    expect(editor(state).feedback).toEqual({ kind: 'invalid', unmapped: false, fields: { repository_url: 'Enter an HTTPS GitHub repository URL without .git.' } });
    replace.mockRejectedValueOnce(new SchemaValidationError('inbound', issues));
    await state.save();
    expect(editor(state).feedback.kind).toBe('uncertain');
    expect(state.canReload).toBe(true);
  });

  it('can retry a failed detail read and shows a missing result rather than creating a replacement', async (): Promise<void> => {
    const source = storedSkillSource();
    const { api, state } = workspace([source]);
    await state.refreshList();
    const missing = new HttpError(404, 'Not found', { detail: { code: 'skill_source_not_found' } });
    vi.spyOn(api, 'get').mockRejectedValueOnce(new NetworkError('failure')).mockRejectedValueOnce(missing);
    await state.open(source.id);
    expect(state.screen).toMatchObject({ kind: 'read-failed' });
    await state.retryOpen();
    expect(state.screen).toMatchObject({ kind: 'missing' });
    const list = vi.spyOn(api, 'list').mockResolvedValueOnce([]);
    await state.back();
    expect(list).toHaveBeenCalledTimes(1);
    expect(state.inventory).toMatchObject({ items: [] });
    expect(state.screen.kind).toBe('list');
  });

  it('blocks further writes when replacement reports that the source no longer exists', async (): Promise<void> => {
    const { api, state } = await opened();
    const replace = vi.spyOn(api, 'replace').mockRejectedValueOnce(new HttpError(404, 'Not found', { detail: { code: 'skill_source_not_found' } }));
    const create = vi.spyOn(api, 'create');
    await state.save();
    expect(editor(state).feedback.kind).toBe('missing');
    await state.save();
    expect(replace).toHaveBeenCalledTimes(1);
    expect(create).not.toHaveBeenCalled();
    await state.back();
    expect(state.screen.kind).toBe('list');
  });

  it('retains a create draft on uncertain save and can reload the confirmed list without replaying the POST', async (): Promise<void> => {
    const { api, state } = workspace();
    await state.refreshList();
    state.create();
    state.chooseSource('public');
    state.change('name', 'Team skills');
    state.change('repository_url', 'https://github.com/team/skills');
    await state.validate();
    const store = api.create.bind(api);
    const create = vi.spyOn(api, 'create').mockImplementationOnce(async (definition): Promise<SkillSource> => {
      await store(definition);
      throw new NetworkError('Response lost');
    });
    await state.save();
    expect(state.inventory).toMatchObject({ items: [] });
    expect(editor(state)).toMatchObject({ target: { kind: 'create' }, draft: { name: 'Team skills' }, feedback: { kind: 'uncertain' } });
    state.backSetup();
    expect(state.screen.kind).toBe('form');
    const list = vi.spyOn(api, 'list').mockRejectedValueOnce(new HttpError(503, 'Unavailable', null));
    await state.refreshList();
    expect(state.inventory.kind).toBe('failed');
    expect(editor(state).draft.name).toBe('Team skills');
    await state.refreshList();
    expect(list).toHaveBeenCalledTimes(2);
    expect(create).toHaveBeenCalledTimes(1);
    expect(state.inventory).toMatchObject({ items: [{ revision: 1, draft: { name: 'Team skills', ref: 'main', directory: '.', access: 'public' } }] });
    expect(editor(state)).toMatchObject({ verifyList: true, feedback: { kind: 'uncertain' } });
    await state.save();
    expect(create).toHaveBeenCalledTimes(1);
  });

  it('cancels validation on dismissal and ignores late completion after reopening', async (): Promise<void> => {
    const { api, state } = workspace();
    const stale = deferred<void>();
    const current = deferred<void>();
    const validate = vi.spyOn(api, 'validate').mockReturnValueOnce(stale.promise).mockReturnValueOnce(current.promise);
    await state.refreshList();
    state.create();
    state.chooseSource('public');
    const oldCheck = state.validate();
    await state.back();
    expect(validate.mock.calls[0]?.[1].aborted).toBe(true);
    expect(state.screen.kind).toBe('list');
    state.create();
    state.chooseSource('public');
    const newCheck = state.validate();
    stale.resolve(undefined);
    await oldCheck;
    expect(state.pending).toBe('validate');
    expect(state.canSave).toBe(false);
    current.reject(new NetworkError('Unavailable'));
    await newCheck;
    expect(state.canSave).toBe(false);
    expect(editor(state).target).toMatchObject({ check: { kind: 'unavailable' } });
  });

  it.each([false, true])('checks an uncertain replacement without discarding the draft (committed: %s)', async (committed: boolean): Promise<void> => {
    const { api, source, state } = await opened();
    const store = api.replace.bind(api);
    const replace = vi.spyOn(api, 'replace').mockImplementationOnce(async (id, command): Promise<SkillSource> => {
      if (committed) await store(id, command);
      throw new NetworkError('Response lost');
    });
    state.change('ref', 'release');
    await state.save();
    expect(state.canSave).toBe(false);

    await state.reload();
    expect(editor(state)).toMatchObject({
      target: { revision: 1 },
      draft: { ref: 'release' },
      feedback: { kind: 'uncertain', checked: { draft: { ref: committed ? 'release' : 'main' } } }
    });
    expect(replace).toHaveBeenCalledTimes(1);
    expect(state.canSave).toBe(!committed);

    if (committed) state.useChecked();
    else await state.save();
    expect(editor(state)).toMatchObject({ target: { id: source.id, revision: 2 }, draft: { ref: 'release' } });
  });

  it.each([
    [new AuthenticationRequiredError(), 'signin'],
    [new HttpError(403, 'raw denied', { detail: 'secret' }), 'forbidden']
  ] as const)('clears protected data and refuses further requests after access loss: %s', async (failure, access): Promise<void> => {
    const { api, state } = await opened();
    state.change('ref', 'private-draft');
    const replace = vi.spyOn(api, 'replace').mockRejectedValueOnce(failure);
    const list = vi.spyOn(api, 'list');
    await state.save();
    expect(state.access).toBe(access);
    expect(state.screen).toEqual({ kind: 'list' });
    expect(state.inventory).not.toHaveProperty('items');
    expect(state.canCreate).toBe(false);
    await state.refreshList();
    await state.save();
    expect(list).not.toHaveBeenCalled();
    expect(replace).toHaveBeenCalledTimes(1);
  });

  it('does not disclose inventory or enable create when opening is denied', async (): Promise<void> => {
    const { api, state } = workspace([storedSkillSource()]);
    vi.spyOn(api, 'list').mockRejectedValueOnce(new HttpError(401, 'Unauthorized', null));
    await state.refreshList();
    expect(state.access).toBe('signin');
    expect(state.inventory).not.toHaveProperty('items');
    expect(state.canCreate).toBe(false);
  });

  it('prevents draft edits, navigation, and duplicate requests while saving', async (): Promise<void> => {
    const { api, state, source } = await opened();
    const pending = deferred<SkillSource>();
    const replace = vi.spyOn(api, 'replace').mockReturnValueOnce(pending.promise);
    state.change('name', 'Revision draft');
    const saving = state.save();
    expect(state.pending).toBe('save');
    expect(state.canSave).toBe(false);
    state.change('name', 'Ignored');
    state.create();
    await state.back();
    await state.open(source.id);
    await state.save();
    expect(replace).toHaveBeenCalledTimes(1);
    expect(editor(state).draft.name).toBe('Revision draft');
    pending.resolve({ ...source, name: 'Server name', configuration_version: 5 });
    await saving;
    expect(state.pending).toBeNull();
    expect(editor(state)).toMatchObject({ target: { revision: 5 }, draft: { name: 'Server name' }, feedback: { kind: 'saved' } });
  });

  it('discards late list results after disposal', async (): Promise<void> => {
    const { api, state } = workspace();
    const pending = deferred<readonly SkillSource[]>();
    const list = vi.spyOn(api, 'list').mockReturnValueOnce(pending.promise);
    const reading = state.refreshList();
    await Promise.resolve();
    expect(list).toHaveBeenCalledTimes(1);
    state.dispose();
    pending.resolve([storedSkillSource()]);
    await reading;
    expect(state.inventory).not.toHaveProperty('items');
    await state.refreshList();
    expect(list).toHaveBeenCalledTimes(1);
  });

  it('ignores a late authorization failure after disposal', async (): Promise<void> => {
    const { api, state } = await opened();
    const pending = deferred<SkillSource>();
    vi.spyOn(api, 'replace').mockReturnValueOnce(pending.promise);
    const saving = state.save();
    state.dispose();
    pending.reject(new AuthenticationRequiredError());
    await saving;
    expect(state.access).toBeNull();
    expect(state.screen.kind).toBe('list');
    expect(state.inventory).not.toHaveProperty('items');
  });
});
