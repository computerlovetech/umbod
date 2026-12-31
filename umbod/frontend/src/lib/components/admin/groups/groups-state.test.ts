import { describe, expect, it, vi } from 'vitest';
import { InMemoryGroupCatalogue } from '#lib/admin/groups/in-memory.js';
import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { GroupsState } from './groups-state.svelte';

const group: CatalogueGroup = { instance_id: 'a'.repeat(32), group_id: ' exact /../ provider ', label: 'Operators', description: 'Manage reports', revision: 1 };

function expectCreated(groups: readonly CatalogueGroup[]): void {
  expect(groups).toHaveLength(1);
  expect(groups[0].instance_id).toMatch(/^[0-9a-f]{32}$/);
  expect(groups[0]).toEqual({ ...group, instance_id: groups[0].instance_id });
}

describe('central group management', () => {
  it('creates groups with exact IDs and trimmed labels', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue();
    const state = new GroupsState(api, []);
    state.create();
    state.setGroupId(group.group_id);
    state.setLabel('  Operators  ');
    state.setDescription(group.description);
    await state.save();
    expectCreated(state.groups);
    expect(state.groups).toEqual(await api.list());
    expect(state.formOpen).toBe(false);
  });
  it('validates and detects duplicates before dispatch and preserves the draft', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue([group]);
    const create = vi.spyOn(api, 'create');
    const state = new GroupsState(api, [group]);
    state.create();
    state.setGroupId(group.group_id);
    state.setLabel(' ');
    await state.save();
    expect(create).not.toHaveBeenCalled();
    state.setLabel('Valid');
    await state.save();
    expect(create).not.toHaveBeenCalled();
    expect(state.error).toBe('A group with this exact Group ID already exists.');
    expect(state.label).toBe('Valid');
    state.setGroupId('different');
    state.setDescription('x'.repeat(2001));
    await state.save();
    expect(create).not.toHaveBeenCalled();
  });
  it('preserves a creation draft when a concurrent idempotent registration has different metadata', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue();
    const state = new GroupsState(api, []);
    state.create();
    state.setGroupId(group.group_id);
    state.setLabel('My draft');
    state.setDescription('My draft description');
    await api.create({ group_id: group.group_id, label: group.label, description: group.description });
    await state.save();
    expectCreated(state.groups);
    expect(state.formOpen).toBe(true);
    expect(state.label).toBe('My draft');
    expect(state.description).toBe('My draft description');
    expect(state.error).toContain('This Group ID now exists with different metadata.');
    expect(state.message).toBe('');
    expect(await api.list()).toEqual(state.groups);
  });
  it('reconciles a same-metadata concurrent idempotent registration', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue();
    const state = new GroupsState(api, []);
    state.create();
    state.setGroupId(group.group_id);
    state.setLabel(group.label);
    state.setDescription(group.description);
    await api.create({ group_id: group.group_id, label: group.label, description: group.description });
    await state.save();
    expectCreated(state.groups);
    expect(state.formOpen).toBe(false);
    expect(state.message).toContain('Group saved');
  });
  it('updates authoritative metadata in place without changing the ID', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue([group]);
    const state = new GroupsState(api, [group]);
    state.edit(group);
    state.setGroupId('changed');
    state.setLabel(' Reporting ');
    await state.save();
    expect(state.groups).toEqual([{ ...group, label: 'Reporting', revision: 2 }]);
    expect(state.groupId).toBe(group.group_id);
  });
  it('preserves conflicting drafts and reloads the revision explicitly before retry', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue([group]);
    const state = new GroupsState(api, [group]);
    state.edit(group);
    state.setLabel('My draft');
    state.setDescription('My description');
    await api.update({ group_id: group.group_id, label: group.label, description: group.description, expected_revision: 1 });
    await state.save();
    expect(state.conflict).toBe(true);
    expect(state.canSave).toBe(false);
    expect(state.label).toBe('My draft');
    await state.reloadRevision();
    expect(state.label).toBe('My draft');
    expect(state.description).toBe('My description');
    expect(state.conflict).toBe(false);
    await state.save();
    expect(state.groups[0]).toEqual({ ...group, label: 'My draft', description: 'My description', revision: 3 });
  });
  it('does not rebind a conflicting draft to a recreated group', async (): Promise<void> => {
    const replacement = { ...group, instance_id: 'b'.repeat(32), revision: 2 };
    const api = new InMemoryGroupCatalogue([replacement]);
    const state = new GroupsState(api, [group]);
    state.edit(group);
    state.setLabel('Draft');
    await state.save();
    expect(state.conflict).toBe(true);
    await state.reloadRevision();
    expect(state.missing).toBe(true);
    expect(state.canSave).toBe(false);
    expect(state.label).toBe('Draft');
    expect(state.groups).toEqual([replacement]);
  });
  it.each([404, 500])('preserves the draft on save failure %s', async (status): Promise<void> => {
    const api = new InMemoryGroupCatalogue([group]);
    vi.spyOn(api, 'update').mockRejectedValue(new HttpError(status, '', null));
    const state = new GroupsState(api, [group]);
    state.edit(group);
    state.setLabel('Draft');
    await state.save();
    expect(state.formOpen).toBe(true);
    expect(state.label).toBe('Draft');
    expect(state.pending).toBe(false);
    expect(state.error).not.toBe('');
    expect(state.groups).toEqual([group]);
  });
  it('prevents duplicate saves and fences disposed responses', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue([group]);
    let complete!: (result: CatalogueGroup) => void;
    const update = vi.spyOn(api, 'update').mockImplementation(() => new Promise((resolve) => { complete = resolve; }));
    const state = new GroupsState(api, [group]);
    state.edit(group);
    state.setLabel('Draft');
    const saving = state.save();
    await state.save();
    state.edit({ ...group, group_id: 'other' });
    expect(update).toHaveBeenCalledTimes(1);
    expect(state.pending).toBe(true);
    expect(state.groupId).toBe(group.group_id);
    state.dispose();
    complete({ ...group, label: 'Late response', revision: 2 });
    await saving;
    expect(state.groups).toEqual([group]);
    expect(state.label).toBe('Draft');
  });
  it('rejects mismatched authoritative identities without reconciling another group', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue([group]);
    vi.spyOn(api, 'update').mockResolvedValue({ ...group, group_id: 'different', label: 'Wrong identity', revision: 2 });
    const state = new GroupsState(api, [group]);
    state.edit(group);
    state.setLabel('Draft');
    await state.save();
    expect(state.groups).toEqual([group]);
    expect(state.label).toBe('Draft');
    expect(state.formOpen).toBe(true);
    expect(state.error).not.toBe('');
    state.dispose();
    expect(state.canSave).toBe(false);
  });
  it('hides protected controls and catalogue when authorization is lost', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue([group]);
    vi.spyOn(api, 'update').mockRejectedValue(new HttpError(403, '', null));
    const state = new GroupsState(api, [group]);
    state.edit(group);
    await state.save();
    expect(state.denied).toBe(true);
    expect(state.formOpen).toBe(false);
    expect(state.groups).toEqual([]);
    expect(state.canSave).toBe(false);
  });
});
