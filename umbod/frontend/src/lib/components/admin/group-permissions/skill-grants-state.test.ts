import { expect, it, vi } from 'vitest';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupSkill } from '#lib/admin/skill-grants/domain/schemas.js';
import type { GroupSkillCatalogue, GroupSkillGrants, SkillGrantResult } from '#lib/admin/skill-grants/port.js';
import type { SkillSource } from '#lib/admin/skill-sources/domain/schemas.js';
import { InMemorySkillSources, storedSkillSource } from '#lib/admin/skill-sources/in-memory.test-support.js';
import type { SkillSources } from '#lib/admin/skill-sources/port.js';
import { deferred } from '#lib/files/fixtures.test-support.js';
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
  await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(1));
  state.show('b');
  await vi.waitFor(() => expect(state.configurationFor(sourceId)?.revision).toBe(2));
  expect(list.mock.calls[0]?.[0]?.aborted).toBe(true);
  previous.resolve([source]);
  await previous.promise;
  expect(state.configurationFor(sourceId)?.revision).toBe(2);
  state.hide();
});

it('prevents duplicate writes through the authoritative refresh', async (): Promise<void> => {
  const write = deferred<SkillGrantResult>();
  const refresh = deferred<GroupSkillCatalogue>();
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false)).mockReturnValueOnce(refresh.promise);
  const change = vi.fn<GroupSkillGrants['change']>().mockReturnValue(write.promise);
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await vi.waitFor(() => expect(state.view.kind).toBe('ready'));
  const skill = visibleSkill(state);
  const saving = state.change('a', skill);
  expect(state.pending).toBe(true);
  await state.change('a', skill);
  write.resolve('applied');
  await vi.waitFor(() => expect(listForGroup).toHaveBeenCalledTimes(2));
  expect(state.pending).toBe(true);
  expect(visibleSkill(state).granted).toBe(false);
  await state.change('a', skill);
  refresh.resolve(catalogue('a', 'instance-a', true));
  await saving;
  await state.change('a', skill);
  expect(change).toHaveBeenCalledExactlyOnceWith('a', 'instance-a', { operation: 'grant', sourceId, name: 'review' }, expect.any(AbortSignal));
  expect(visibleSkill(state).granted).toBe(true);
  expect(state.pending).toBe(false);
});

it('reloads a changed group instance without replaying and uses the new instance only on explicit action', async (): Promise<void> => {
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'old-instance', false))
    .mockResolvedValue(catalogue('a', 'replacement-instance', true));
  const change = vi.fn<GroupSkillGrants['change']>().mockResolvedValueOnce('group_instance_changed').mockResolvedValueOnce('applied');
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await vi.waitFor(() => expect(state.view.kind).toBe('ready'));
  await state.change('a', visibleSkill(state));
  expect(change).toHaveBeenCalledTimes(1);
  expect(listForGroup).toHaveBeenCalledTimes(2);
  expect(state.changeNotice).toBe('group-changed');
  expect(visibleSkill(state).granted).toBe(true);
  await state.change('a', visibleSkill(state));
  expect(change).toHaveBeenLastCalledWith('a', 'replacement-instance', { operation: 'revoke', sourceId, name: 'review' }, expect.any(AbortSignal));
});

it('refreshes the catalogue after a publication conflict without replaying the write', async (): Promise<void> => {
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'instance-a', false))
    .mockResolvedValueOnce({ group_id: 'a', groupInstance: 'instance-a', items: [] });
  const change = vi.fn<GroupSkillGrants['change']>().mockResolvedValue('publication_not_current');
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await vi.waitFor(() => expect(state.view.kind).toBe('ready'));
  await state.change('a', visibleSkill(state));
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
  await vi.waitFor(() => expect(state.view.kind).toBe('ready'));
  await state.change('a', visibleSkill(state));
  expect(state.changeNotice).toBe('group-changed');
  expect(state.canEdit).toBe(instance !== null);
  expect(visibleSkill(state).granted).toBe(false);
  expect(change).toHaveBeenCalledTimes(1);
});

it.each(['applied', 'group_instance_changed'] as const)('ignores a previous group’s late %s result', async (outcome): Promise<void> => {
  const write = deferred<SkillGrantResult>();
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>((groupId) => Promise.resolve(catalogue(groupId, `instance-${groupId}`, false)));
  const change = vi.fn<GroupSkillGrants['change']>().mockReturnValue(write.promise);
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await vi.waitFor(() => expect(state.view.kind).toBe('ready'));
  const saving = state.change('a', visibleSkill(state));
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
  const refresh = deferred<GroupSkillCatalogue>();
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockResolvedValueOnce(catalogue('a', 'old-instance', false))
    .mockReturnValueOnce(refresh.promise)
    .mockResolvedValueOnce(catalogue('b', 'instance-b', false))
    .mockResolvedValueOnce(catalogue('a', 'new-instance', false));
  const change = vi.fn<GroupSkillGrants['change']>().mockResolvedValue('applied');
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await vi.waitFor(() => expect(state.view.kind).toBe('ready'));
  const oldSkill = visibleSkill(state);
  const saving = state.change('a', oldSkill);
  await vi.waitFor(() => expect(listForGroup).toHaveBeenCalledTimes(2));
  state.show('b');
  state.show('a');
  await vi.waitFor(() => expect(state.view).toMatchObject({ kind: 'ready', groupId: 'a' }));
  expect(listForGroup.mock.calls[1]?.[1].aborted).toBe(true);
  refresh.resolve(catalogue('a', 'old-instance', true));
  await saving;
  await state.change('a', oldSkill);
  expect(visibleSkill(state).granted).toBe(false);
  expect(change).toHaveBeenCalledTimes(1);
});

it.each([new AuthenticationRequiredError(), new HttpError(403, 'Forbidden', null)])('clears protected skill details when a write loses authorization', async (error): Promise<void> => {
  const listForGroup = vi.fn<GroupSkillGrants['listForGroup']>().mockResolvedValue(catalogue('a', 'instance-a', false));
  const change = vi.fn<GroupSkillGrants['change']>().mockRejectedValue(error);
  const state = new SkillGrantsState({ listForGroup, change }, new InMemorySkillSources());
  state.show('a');
  await vi.waitFor(() => expect(state.view.kind).toBe('ready'));
  await state.change('a', visibleSkill(state));
  expect(state.view).toEqual({ kind: 'denied', groupId: 'a' });
  expect(state.canEdit).toBe(false);
  expect(listForGroup).toHaveBeenCalledTimes(1);
});
