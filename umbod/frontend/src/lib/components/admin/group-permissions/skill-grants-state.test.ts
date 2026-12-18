import { expect, it, vi } from 'vitest';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupSkill } from '#lib/admin/skill-grants/domain/schemas.js';
import type { GroupSkillCatalogue, GroupSkillGrants, SkillGrantResult } from '#lib/admin/skill-grants/port.js';
import type { SkillSource } from '#lib/admin/skill-sources/domain/schemas.js';
import { InMemorySkillSources, storedSkillSource } from '#lib/admin/skill-sources/in-memory.test-support.js';
import type { SkillSources } from '#lib/admin/skill-sources/port.js';
import { SkillGrantsState } from './skill-grants-state.svelte.js';

const sourceId = '28e5381a-5e82-4caa-a404-67139d683335';

function catalogue(groupId: string, instance: string | null, granted: boolean): GroupSkillCatalogue {
  return {
    group_id: groupId, groupInstance: instance,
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
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>().mockResolvedValue(catalogue('a', 'instance-a', false));
  const sources = new InMemorySkillSources([future, github]);
  const discover = vi.spyOn(sources, 'listTypes');
  const state = new SkillGrantsState({ listForGroup, change: vi.fn<GroupSkillGrants['change']>() }, sources);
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
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false))
    .mockResolvedValueOnce(catalogue('b', 'instance-b', false));
  const state = new SkillGrantsState({ listForGroup, change: vi.fn<GroupSkillGrants['change']>() }, { list });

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
  const write = Promise.withResolvers<SkillGrantResult>();
  const refresh = Promise.withResolvers<GroupSkillCatalogue>();
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false)).mockReturnValueOnce(refresh.promise);
  const change = vi.fn<GroupSkillGrants['change']>().mockReturnValue(write.promise);
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  const skill = visibleSkill(state);
  stageToggle(state, skill);
  expect(change).not.toHaveBeenCalled();
  const saving = state.save();
  expect(state.pending).toBe(true);
  await state.save();
  write.resolve('applied');
  await afterPendingUpdates(() => expect(listForGroup).toHaveBeenCalledTimes(2));
  expect(state.pending).toBe(true);
  expect(visibleSkill(state).granted).toBe(false);
  await state.save();
  refresh.resolve(catalogue('a', 'instance-a', true));
  await saving;
  stageToggle(state, skill);
  await state.save();
  expect(change).toHaveBeenCalledExactlyOnceWith('a', 'instance-a', { operation: 'grant', sourceId, name: 'review' }, expect.any(AbortSignal));
  expect(visibleSkill(state).granted).toBe(true);
  expect(state.pending).toBe(false);
});

it('reconciles partial saves across sources and retries only the remaining draft', async (): Promise<void> => {
  const first = catalogue('a', 'instance-a', false).items[0];
  const second = { ...first, source_id: '70cb85e9-b187-4a1f-9014-3c0e67c04bd1', granted: true };
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce({ group_id: 'a', groupInstance: 'instance-a', items: [first, second] })
    .mockResolvedValueOnce({ group_id: 'a', groupInstance: 'instance-a', items: [{ ...first, granted: true }, second] })
    .mockResolvedValueOnce({ group_id: 'a', groupInstance: 'instance-a', items: [{ ...first, granted: true }, { ...second, granted: false }] });
  const change = vi.fn<GroupSkillGrants['change']>().mockResolvedValueOnce('applied').mockRejectedValueOnce(new Error('Unavailable')).mockResolvedValueOnce('applied');
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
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
  expect(change.mock.calls.map((call) => call[2])).toEqual([{ operation: 'grant', sourceId, name: first.name }, revoke, revoke]);
  expect(state.hasUnsavedChanges).toBe(false);
  expect(state.changeNotice).toBeNull();
});

it('reports a clean draft when an authoritative refresh confirms a write whose response was lost', async (): Promise<void> => {
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false))
    .mockResolvedValueOnce(catalogue('a', 'instance-a', true));
  const change = vi.fn<GroupSkillGrants['change']>().mockRejectedValueOnce(new Error('Connection lost'));
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(visibleSkill(state).granted).toBe(true);
  expect(state.hasUnsavedChanges).toBe(false);
  expect(state.changeNotice).toBeNull();
});

it('keeps publication conflict feedback when the editor is suspended before a reload retry', async (): Promise<void> => {
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false))
    .mockRejectedValueOnce(new Error('Unavailable'))
    .mockResolvedValueOnce({ group_id: 'a', groupInstance: 'instance-a', items: [] });
  const change = vi.fn<GroupSkillGrants['change']>().mockResolvedValue('publication_not_current');
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  state.suspend();
  state.show('a');
  expect(state.view.kind).toBe('unavailable');
  expect(state.changeNotice).toBe('publication-changed');
  state.retry();
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  expect(state.changeNotice).toBe('publication-changed');
  expect(state.hasUnsavedChanges).toBe(false);
});

it('reloads a changed group instance without replaying and uses the new instance only on explicit action', async (): Promise<void> => {
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'old-instance', false))
    .mockResolvedValue(catalogue('a', 'replacement-instance', true));
  const change = vi.fn<GroupSkillGrants['change']>().mockResolvedValueOnce('group_instance_changed').mockResolvedValueOnce('applied');
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(change).toHaveBeenCalledTimes(1);
  expect(listForGroup).toHaveBeenCalledTimes(2);
  expect(state.changeNotice).toBe('group-changed');
  expect(visibleSkill(state).granted).toBe(true);
  stageToggle(state);
  await state.save();
  expect(change).toHaveBeenLastCalledWith('a', 'replacement-instance', { operation: 'revoke', sourceId, name: 'review' }, expect.any(AbortSignal));
});

it('refreshes the catalogue after a publication conflict without replaying the write', async (): Promise<void> => {
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false))
    .mockResolvedValueOnce({ group_id: 'a', groupInstance: 'instance-a', items: [] });
  const change = vi.fn<GroupSkillGrants['change']>().mockResolvedValue('publication_not_current');
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(state.changeNotice).toBe('publication-changed');
  expect(state.view).toMatchObject({ kind: 'ready', sources: [] });
  expect(listForGroup).toHaveBeenCalledTimes(2);
  expect(change).toHaveBeenCalledTimes(1);
});

it.each(['replacement-instance', null])('reports a changed group when a successful write refresh returns %j', async (instance): Promise<void> => {
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'expected-instance', false))
    .mockResolvedValueOnce(catalogue('a', instance, false));
  const change = vi.fn<GroupSkillGrants['change']>().mockResolvedValue('applied');
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(state.changeNotice).toBe('group-changed');
  expect(state.canEdit).toBe(instance !== null);
  expect(visibleSkill(state).granted).toBe(false);
  expect(change).toHaveBeenCalledTimes(1);
});

it.each(['applied', 'group_instance_changed'] as const)('ignores a previous group’s late %s result', async (outcome): Promise<void> => {
  const write = Promise.withResolvers<SkillGrantResult>();
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>((groupId) => Promise.resolve(catalogue(groupId, `instance-${groupId}`, false)));
  const change = vi.fn<GroupSkillGrants['change']>().mockReturnValue(write.promise);
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  const saving = state.save();
  state.show('b');
  expect(change.mock.calls[0]?.[3].aborted).toBe(true);
  write.resolve(outcome);
  await saving;
  expect(listForGroup).toHaveBeenCalledTimes(2);
  expect(state.view).toMatchObject({ kind: 'ready', groupId: 'b' });
  expect(state.changeNotice).toBeNull();
  expect(state.pending).toBe(false);
});

it('ignores a late refresh after the selection changes away and back', async (): Promise<void> => {
  const refresh = Promise.withResolvers<GroupSkillCatalogue>();
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'old-instance', false))
    .mockReturnValueOnce(refresh.promise)
    .mockResolvedValueOnce(catalogue('b', 'instance-b', false))
    .mockResolvedValueOnce(catalogue('a', 'new-instance', false));
  const change = vi.fn<GroupSkillGrants['change']>().mockResolvedValue('applied');
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  const oldSkill = visibleSkill(state);
  stageToggle(state, oldSkill);
  const saving = state.save();
  await afterPendingUpdates(() => expect(listForGroup).toHaveBeenCalledTimes(2));
  state.show('b');
  state.show('a');
  await afterPendingUpdates(() => expect(state.view).toMatchObject({ kind: 'ready', groupId: 'a' }));
  expect(listForGroup.mock.calls[1]?.[1].aborted).toBe(true);
  refresh.resolve(catalogue('a', 'old-instance', true));
  await saving;
  stageToggle(state, oldSkill);
  await state.save();
  expect(visibleSkill(state).granted).toBe(false);
  expect(change).toHaveBeenCalledTimes(1);
});

it.each([new AuthenticationRequiredError(), new HttpError(403, 'Forbidden', null)])('clears protected skill details when a write loses authorization', async (error): Promise<void> => {
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>().mockResolvedValue(catalogue('a', 'instance-a', false));
  const change = vi.fn<GroupSkillGrants['change']>().mockRejectedValue(error);
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await afterPendingUpdates(() => expect(state.view.kind).toBe('ready'));
  stageToggle(state);
  await state.save();
  expect(state.view).toEqual({ kind: 'denied', groupId: 'a' });
  expect(state.canEdit).toBe(false);
  expect(listForGroup).toHaveBeenCalledTimes(1);
});
