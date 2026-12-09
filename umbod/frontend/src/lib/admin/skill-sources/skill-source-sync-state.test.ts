import { expect, it, vi } from 'vitest';
import { AuthenticationRequiredError, HttpError, NetworkError } from '#lib/admin/infrastructure/transport.js';
import type { SkillSourcePreview, SkillSourceSyncStatus } from './domain/sync-schemas.js';
import { deferred, InMemorySkillSources, storedSkillSource } from './in-memory.test-support.js';
import { interpretSkillSourceError } from './skill-source-state-errors.js';
import { interpretSkillSourceSyncError } from './skill-source-sync-errors.js';
import { SkillSourceSyncState } from './skill-source-sync-state.svelte.js';
import { SkillSourcesState } from './skill-sources-state.svelte.js';
import { InMemorySkillSourceSync, previewCandidate } from './sync.test-support.js';

const source = storedSkillSource();
const target = { id: source.id, revision: source.configuration_version };

async function opened(): Promise<{ api: InMemorySkillSourceSync; state: SkillSourceSyncState }> {
  const api = new InMemorySkillSourceSync();
  const state = new SkillSourceSyncState(api, interpretSkillSourceSyncError, (): void => {
    throw new Error('Unexpected access loss');
  });
  state.select(target);
  await vi.waitFor(() => expect(state.view.canPreview).toBe(true));
  return { api, state };
}

it('previews the selected revision, fences obsolete results, and prevents duplicate preview clicks', async (): Promise<void> => {
  const { api, state } = await opened();
  const pending = deferred<SkillSourcePreview>();
  const preview = vi.spyOn(api, 'preview').mockReturnValueOnce(pending.promise);
  const checking = state.preview();
  expect(state.view.pending).toBe('preview');
  await state.preview();
  expect(preview).toHaveBeenCalledExactlyOnceWith(source.id, { expected_configuration_version: 1 });

  state.select(null);
  api.status = { configuration_version: 2, published: { kind: 'unpublished' } };
  state.select({ ...target, revision: 2 });
  expect(state.view.pending).toBe('preview');
  await state.preview();
  expect(preview).toHaveBeenCalledTimes(1);
  pending.resolve(previewCandidate);
  await checking;
  await vi.waitFor(() => expect(state.view.canPreview).toBe(true));
  expect(state.view.candidate).toBeNull();
  expect(state.view.status).toEqual(api.status);
});

it('automatically previews a reselected revision after an obsolete preview finishes', async (): Promise<void> => {
  const { api, state } = await opened();
  const pending = deferred<SkillSourcePreview>();
  const preview = vi.spyOn(api, 'preview').mockReturnValueOnce(pending.promise);
  const stale = state.preview();
  state.select(null);
  state.select(target, true);
  expect(preview).toHaveBeenCalledTimes(1);

  pending.resolve({ ...previewCandidate, commit_id: 'obsolete' });
  await stale;
  await vi.waitFor(() => expect(state.view.candidate).toEqual(previewCandidate));
  expect(preview.mock.calls).toEqual([
    [source.id, { expected_configuration_version: 1 }],
    [source.id, { expected_configuration_version: 1 }]
  ]);
});

it('retains the reviewed candidate after a confirmed upstream failure but not a lost response', async (): Promise<void> => {
  const { api, state } = await opened();
  await state.preview();
  vi.spyOn(api, 'preview')
    .mockRejectedValueOnce(new HttpError(422, 'Unavailable', { detail: { code: 'invalid_skill' } }))
    .mockRejectedValueOnce(new NetworkError('Lost response'));

  await state.preview();
  expect(state.view.issue).toBe('invalid_skill');
  expect(state.view.candidate).toEqual(previewCandidate);
  expect(state.view.canPublish).toBe(true);

  await state.preview();
  expect(state.view.candidate).toBeNull();
  expect(state.view.canPublish).toBe(false);
});

it('rejects a preview based on a publication newer than the checked baseline', async (): Promise<void> => {
  const { api, state } = await opened();
  api.candidate = { ...previewCandidate, publication_version: 1 };
  await state.preview();
  expect(state.view.issue).toBe('stale_preview');
  expect(state.view.candidate).toBeNull();
  expect(state.view.canPublish).toBe(false);
  expect(state.view.canPreview).toBe(false);
});

it.each([0, 1])('gates removing all published skills with %s skills in the new snapshot, and blocks repeats', async (skillCount): Promise<void> => {
  const { api, state } = await opened();
  api.status = {
    configuration_version: 1,
    published: { kind: 'published', configuration_version: 1, publication_version: 2, commit_id: 'old', skill_count: 2 }
  };
  api.candidate = {
    ...previewCandidate, publication_version: 2, skill_count: skillCount,
    diff: { added: skillCount ? ['replacement'] : [], changed: [], removed: ['a', 'b'] }
  };
  const publish = vi.spyOn(api, 'publish');
  await state.checkStatus();
  await state.preview();
  expect(state.view.removesAll).toBe(true);
  await state.publish();
  expect(publish).not.toHaveBeenCalled();

  const publishing = state.publishRemoval();
  expect(state.view.pending).toBe('publish');
  await state.publishRemoval();
  await publishing;
  expect(publish).toHaveBeenCalledExactlyOnceWith(source.id, previewCandidate.candidate_id);
  expect(state.view.status).toEqual(api.status);
  expect(state.view.status?.published).toMatchObject({ kind: 'published', publication_version: 3, skill_count: skillCount });
  expect(state.view.candidate).toBeNull();
});

it('keeps publication uncertain until an explicit status check reconciles without replaying', async (): Promise<void> => {
  const { api, state } = await opened();
  const store = api.publish.bind(api);
  const publish = vi.spyOn(api, 'publish').mockImplementationOnce(async (id, candidateId): Promise<never> => {
    await store(id, candidateId);
    throw new NetworkError('Lost response');
  });
  await state.preview();
  await state.publish();
  expect(state.view.uncertain).toBe(true);
  expect(state.view.status?.published.kind).toBe('unpublished');
  expect(state.view.candidate).toBeNull();
  expect(state.view.canPreview).toBe(false);
  await state.publish();
  expect(publish).toHaveBeenCalledTimes(1);

  vi.spyOn(api, 'getSyncStatus').mockRejectedValueOnce(new NetworkError('Unavailable'));
  await state.checkStatus();
  expect(state.view.uncertain).toBe(true);
  await state.checkStatus();
  expect(state.view.uncertain).toBe(false);
  expect(state.view.status?.published).toMatchObject({ kind: 'published', commit_id: previewCandidate.commit_id });
  expect(publish).toHaveBeenCalledTimes(1);
});

it('returns setup to review when a publication needs explicit status recovery', async (): Promise<void> => {
  const api = new InMemorySkillSourceSync();
  const state = new SkillSourcesState(new InMemorySkillSources(), interpretSkillSourceError, api, interpretSkillSourceSyncError);
  const publish = vi.spyOn(api, 'publish').mockRejectedValueOnce(new NetworkError('Lost response'));
  await state.refreshList();
  state.create();
  state.chooseProvider('github');
  state.change('name', 'Team skills');
  state.change('repository_url', 'https://github.com/team/skills');
  await state.saveAndPreview();
  await vi.waitFor(() => expect(state.sync.view.canPublish).toBe(true));

  state.confirmSetup();
  await state.publishSetup();
  expect(state.screen).toMatchObject({ kind: 'setup', step: 'review' });
  expect(state.sync.view.uncertain).toBe(true);
  state.confirmSetup();
  expect(state.screen).toMatchObject({ step: 'review' });
  await state.sync.checkStatus();
  expect(state.sync.view.uncertain).toBe(false);
  expect(state.sync.view.candidate).toBeNull();
  expect(publish).toHaveBeenCalledTimes(1);
});

it('keeps the previous live snapshot when published for a different configuration', async (): Promise<void> => {
  const { api, state } = await opened();
  api.status = {
    configuration_version: 2,
    published: { kind: 'published', configuration_version: 1, publication_version: 1, commit_id: 'old', skill_count: 2 }
  };
  await state.checkStatus();
  expect(state.view.configurationChanged).toBe(true);
  expect(state.view.canPreview).toBe(false);
  expect(state.view.status?.published).toEqual(api.status.published);
});

it('keeps the previous publication and reload warning when both configuration and status refresh fail', async (): Promise<void> => {
  const config = new InMemorySkillSources([source]);
  const api = new InMemorySkillSourceSync();
  api.status = {
    configuration_version: 2,
    published: { kind: 'published', configuration_version: 1, publication_version: 1, commit_id: 'prior', skill_count: 1 }
  };
  const state = new SkillSourcesState(config, interpretSkillSourceError, api, interpretSkillSourceSyncError);
  await state.refreshList();
  await state.open(source.id);
  await vi.waitFor(() => expect(state.sync.view.configurationChanged).toBe(true));
  vi.spyOn(config, 'get').mockRejectedValueOnce(new NetworkError('Lost response'));
  vi.spyOn(api, 'getSyncStatus').mockRejectedValueOnce(new NetworkError('Unavailable'));

  await state.reload();
  await state.sync.checkStatus();
  expect(state.canReload).toBe(true);
  expect(state.sync.view).toMatchObject({ status: api.status, lastConfirmed: true, configurationChanged: true, canPreview: false, canPublish: false });
});

it('wipes workspace data on sync auth loss and fences protected results from an obsolete request', async (): Promise<void> => {
  const config = new InMemorySkillSources([source]);
  const api = new InMemorySkillSourceSync();
  const pending = deferred<SkillSourceSyncStatus>();
  vi.spyOn(api, 'getSyncStatus').mockReturnValueOnce(pending.promise);
  vi.spyOn(api, 'preview').mockRejectedValueOnce(new AuthenticationRequiredError());
  const state = new SkillSourcesState(config, interpretSkillSourceError, api, interpretSkillSourceSyncError);
  await state.refreshList();
  await state.open(source.id);
  state.change('name', 'Unsaved name');
  expect(state.sync.view.active).toBe(false);
  state.change('name', source.name);
  await vi.waitFor(() => expect(state.sync.view.canPreview).toBe(true));
  await state.sync.preview();
  expect(state.access).toBe('signin');
  expect(state.screen).toEqual({ kind: 'list' });
  expect(state.inventory).not.toHaveProperty('items');
  pending.resolve(api.status);
  await pending.promise;
  expect(state.sync.view.status).toBeNull();
  expect(state.sync.view.candidate).toBeNull();
});

it.each([[503, 'upstream_rate_limited'], [504, 'upstream_timed_out']] as const)(
  'allows retry after GitHub returns %s with %s', async (status, code): Promise<void> => {
    const { api, state } = await opened();
    const spy = vi.spyOn(api, 'preview').mockRejectedValueOnce(new HttpError(status, 'raw text', { detail: { code, message: 'raw body' } }));
    await state.preview();
    expect(state.view.issue).toBe(code);
    expect(state.view.canPreview).toBe(true);
    expect(state.view.canPublish).toBe(false);
    await state.preview();
    expect(state.view.issue).toBeNull();
    expect(state.view.candidate).toEqual(previewCandidate);
    expect(spy).toHaveBeenCalledTimes(2);
  }
);
