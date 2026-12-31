import { expect, it, vi } from 'vitest';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupSkill } from '#lib/admin/skill-grants/domain/schemas.js';
import type { SkillGrantAdapter, SkillSnapshot } from './skill-grant-adapters';
import type { SkillSource } from '#lib/admin/skill-sources/domain/schemas.js';
import { InMemorySkillSources, storedSkillSource } from '#lib/admin/skill-sources/in-memory.test-support.js';
import type { SkillSources } from '#lib/admin/skill-sources/port.js';
import { SkillGrantsState } from './skill-grants-state.svelte.js';

const sourceId = '28e5381a-5e82-4caa-a404-67139d683335';

function catalogue(groupId: string, instance: string | null, granted: boolean): SkillSnapshot {
  return {
    id: groupId, version: instance,
    items: [{ source_id: sourceId, source_label: 'Team skills', name: 'review', description: 'Review code.', granted }]
  };
}

function visibleSkill(state: SkillGrantsState): Readonly<GroupSkill> {
  const view = state.view;
  const skill = view.kind === 'ready' ? view.sources[0]?.skills[0] : undefined;
  if (!skill) throw new Error('Expected the skill catalogue to be ready');
  return skill;
}

function stageToggle(state: SkillGrantsState, skill: Readonly<GroupSkill> = visibleSkill(state)): void {
  state.stageAccess('a', skill, !skill.granted);
}

it('keeps grant authority independent from an unsupported source with GitHub-shaped metadata', async (): Promise<void> => {
  const github = storedSkillSource();
  const future = { ...github, id: sourceId, type: 'unsupported' as const, provider: 'future' };
  const read = vi.fn<SkillGrantAdapter['read']>().mockResolvedValue(catalogue('a', 'instance-a', false));
  const sources = new InMemorySkillSources([future, github]);
  const discover = vi.spyOn(sources, 'listTypes');
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: vi.fn<SkillGrantAdapter['write']>() }, sources);
  try {
    state.show('a');
    await afterPendingUpdates(() => expect(state.configurationFor(github.id)?.reference).toBe(github.config.repository_url));
    expect(state.configurationFor(sourceId)).toBeUndefined();
    expect(discover).not.toHaveBeenCalled();
    stageToggle(state);
    expect(state.canSave).toBe(true);
  } finally {
    state.hide();
  }
});

it('ignores a source configuration response after switching groups', async (): Promise<void> => {
  const previous = Promise.withResolvers<readonly SkillSource[]>();
  const source = { ...storedSkillSource(), id: sourceId };
  const list = vi.fn<SkillSources['list']>()
    .mockReturnValueOnce(previous.promise)
    .mockResolvedValueOnce([{ ...source, configuration_version: 2 }]);
  const read = vi.fn<SkillGrantAdapter['read']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false))
    .mockResolvedValueOnce(catalogue('b', 'instance-b', false));
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: vi.fn<SkillGrantAdapter['write']>() }, { list });

  state.show('a');
  await afterPendingUpdates(() => expect(list).toHaveBeenCalledTimes(1));
  state.show('b');
  await afterPendingUpdates(() => expect(state.configurationFor(sourceId)?.revision).toBe(2));
  expect(list.mock.calls[0]?.[0]?.aborted).toBe(true);
  previous.resolve([source]);
  await previous.promise;
  expect(state.configurationFor(sourceId)?.revision).toBe(2);
  state.hide();
});

it('prevents duplicate writes through the authoritative refresh', async (): Promise<void> => {
  const write = Promise.withResolvers<void>();
  const refresh = Promise.withResolvers<SkillSnapshot>();
  const read = vi.fn<SkillGrantAdapter['read']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false)).mockReturnValueOnce(refresh.promise);
  const change = vi.fn<SkillGrantAdapter['write']>().mockReturnValue(write.promise);
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  const skill = visibleSkill(state);
  stageToggle(state, skill);
  expect(change).not.toHaveBeenCalled();
  const saving = state.save();
  expect(state.pending).toBe(true);
  await state.save();
  write.resolve();
  await afterPendingUpdates(() => expect(read).toHaveBeenCalledTimes(2));
  expect(state.pending).toBe(true);
  expect(visibleSkill(state).granted).toBe(false);
  await state.save();
  refresh.resolve(catalogue('a', 'instance-a', true));
  await saving;
  stageToggle(state, skill);
  await state.save();
  expect(change).toHaveBeenCalledExactlyOnceWith('a', 'instance-a', { changes: [{ operation: 'grant', sourceId, name: 'review' }], direct: [], enabled: true }, expect.any(AbortSignal));
  expect(visibleSkill(state).granted).toBe(true);
  expect(state.pending).toBe(false);
});

it('reconciles partial saves across sources and retries only the remaining draft', async (): Promise<void> => {
  const first = catalogue('a', 'instance-a', false).items[0];
  const second = { ...first, source_id: '70cb85e9-b187-4a1f-9014-3c0e67c04bd1', granted: true };
  const read = vi.fn<SkillGrantAdapter['read']>()
    .mockResolvedValueOnce({ id: 'a', version: 'instance-a', items: [first, second] })
    .mockResolvedValueOnce({ id: 'a', version: 'instance-a', items: [{ ...first, granted: true }, second] })
    .mockResolvedValueOnce({ id: 'a', version: 'instance-a', items: [{ ...first, granted: true }, { ...second, granted: false }] });
  const change = vi.fn<SkillGrantAdapter['write']>().mockRejectedValueOnce(new Error('Unavailable')).mockResolvedValueOnce(undefined);
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  if (state.view.kind !== 'ready') throw new Error('Expected published skills');
  for (const skill of state.view.sources.flatMap((source) => source.skills)) stageToggle(state, skill);
  expect(change).not.toHaveBeenCalled();
  await state.save();
  expect(state.changeNotice).toBe('write-failed');
  expect(state.canSave).toBe(true);
  await state.save();
  const revoke = { operation: 'revoke', sourceId: second.source_id, name: second.name };
  expect(change.mock.calls.flatMap((call) => call[2].changes)).toEqual([{ operation: 'grant', sourceId, name: first.name }, revoke, revoke]);
  expect(state.hasUnsavedChanges).toBe(false);
  expect(state.changeNotice).toBeNull();
});

it('reports a clean draft when an authoritative refresh confirms a write whose response was lost', async (): Promise<void> => {
  const read = vi.fn<SkillGrantAdapter['read']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false))
    .mockResolvedValueOnce(catalogue('a', 'instance-a', true));
  const change = vi.fn<SkillGrantAdapter['write']>().mockRejectedValueOnce(new Error('Connection lost'));
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(visibleSkill(state).granted).toBe(true);
  expect(state.hasUnsavedChanges).toBe(false);
  expect(state.changeNotice).toBeNull();
});

it('keeps publication conflict feedback through a failed reload and retry', async (): Promise<void> => {
  const read = vi.fn<SkillGrantAdapter['read']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false))
    .mockRejectedValueOnce(new Error('Unavailable'))
    .mockResolvedValueOnce({ id: 'a', version: 'instance-a', items: [] });
  const change = vi.fn<SkillGrantAdapter['write']>().mockRejectedValue(new HttpError(409, 'Conflict', { detail: { code: 'publication_not_current' } }));
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(state.view.kind).toBe('unavailable');
  expect(state.changeNotice).toBe('publication-changed');
  state.retry();
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  expect(state.changeNotice).toBe('publication-changed');
  expect(state.hasUnsavedChanges).toBe(false);
});

it('blocks edits after an instance conflict without looking up another group', async (): Promise<void> => {
  const read = vi.fn<SkillGrantAdapter['read']>().mockResolvedValue(catalogue('a', 'old-instance', false));
  const write = vi.fn<SkillGrantAdapter['write']>().mockRejectedValue(new HttpError(409, 'Conflict', { detail: { code: 'group_instance_changed' } }));
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  state.retry();
  expect(write).toHaveBeenCalledOnce();
  expect(read).toHaveBeenCalledOnce();
  expect(state.changeNotice).toBe('group-changed');
  expect(state.canEdit).toBe(false);
  expect(state.hasUnsavedChanges).toBe(false);
});

it('refreshes the catalogue after a publication conflict without replaying the write', async (): Promise<void> => {
  const read = vi.fn<SkillGrantAdapter['read']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false))
    .mockResolvedValueOnce({ id: 'a', version: 'instance-a', items: [] });
  const change = vi.fn<SkillGrantAdapter['write']>().mockRejectedValue(new HttpError(409, 'Conflict', { detail: { code: 'publication_not_current' } }));
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(state.changeNotice).toBe('publication-changed');
  expect(state.view).toMatchObject({ kind: 'ready', sources: [] });
  expect(read).toHaveBeenCalledTimes(2);
  expect(change).toHaveBeenCalledTimes(1);
});

it('acknowledges a completed write even when refresh fails', async (): Promise<void> => {
  const read = vi.fn<SkillGrantAdapter['read']>()
    .mockResolvedValueOnce(catalogue('a', 'expected-instance', false))
    .mockRejectedValueOnce(new Error('Unavailable'));
  const change = vi.fn<SkillGrantAdapter['write']>().mockResolvedValue(undefined);
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(state.changeNotice).toBe('refresh-failed');
  expect(state.canEdit).toBe(false);
  expect(state.hasUnsavedChanges).toBe(false);
  expect(change).toHaveBeenCalledTimes(1);
});

it.each(['applied', 'group_instance_changed'] as const)('ignores a previous group’s late %s result', async (outcome): Promise<void> => {
  const write = Promise.withResolvers<void>();
  const read = vi.fn<SkillGrantAdapter['read']>((groupId) => Promise.resolve(catalogue(groupId, `instance-${groupId}`, false)));
  const change = vi.fn<SkillGrantAdapter['write']>().mockReturnValue(write.promise);
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  const saving = state.save();
  state.show('b');
  expect(change.mock.calls[0]?.[3].aborted).toBe(true);
  if (outcome === 'applied') write.resolve();
  else write.reject(new HttpError(409, 'Conflict', { detail: { code: outcome } }));
  await saving;
  expect(read).toHaveBeenCalledTimes(2);
  expect(state.view).toMatchObject({ kind: 'ready', targetId: 'b' });
  expect(state.changeNotice).toBeNull();
  expect(state.pending).toBe(false);
});

it('ignores a late refresh after the selection changes away and back', async (): Promise<void> => {
  const refresh = Promise.withResolvers<SkillSnapshot>();
  const read = vi.fn<SkillGrantAdapter['read']>()
    .mockResolvedValueOnce(catalogue('a', 'old-instance', false))
    .mockReturnValueOnce(refresh.promise)
    .mockResolvedValueOnce(catalogue('b', 'instance-b', false))
    .mockResolvedValueOnce(catalogue('a', 'new-instance', false));
  const change = vi.fn<SkillGrantAdapter['write']>().mockResolvedValue(undefined);
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  const oldSkill = visibleSkill(state);
  stageToggle(state, oldSkill);
  const saving = state.save();
  await afterPendingUpdates(() => expect(read).toHaveBeenCalledTimes(2));
  state.show('b');
  state.show('a');
  await afterPendingUpdates(() => expect(state.view).toMatchObject({ kind: 'ready', targetId: 'a' }));
  expect(read.mock.calls[1]?.[1].aborted).toBe(true);
  refresh.resolve(catalogue('a', 'old-instance', true));
  await saving;
  stageToggle(state, oldSkill);
  await state.save();
  expect(visibleSkill(state).granted).toBe(false);
  expect(change).toHaveBeenCalledTimes(1);
});

it.each([new AuthenticationRequiredError(), new HttpError(403, 'Forbidden', null)])('clears protected skill details when a write loses authorization', async (error): Promise<void> => {
  const read = vi.fn<SkillGrantAdapter['read']>().mockResolvedValue(catalogue('a', 'instance-a', false));
  const change = vi.fn<SkillGrantAdapter['write']>().mockRejectedValue(error);
  const state = new SkillGrantsState({ refreshAfterWrite: true, read, write: change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(state.view).toEqual({ kind: 'denied', targetId: 'a' });
  expect(state.canEdit).toBe(false);
  expect(read).toHaveBeenCalledTimes(1);
});
