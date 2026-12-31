import { stubDecisionLocks } from '#lib/components/standalone-setup/decision-locks.test-support.js';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import { InMemoryGroupCatalogue } from '#lib/admin/groups/in-memory.js';
import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import { groupReview } from '#lib/components/deletion-review/review.test-support.js';
import GroupsManager from './GroupsManager.svelte';
import GroupsWorkspace from './GroupsWorkspace.svelte';
import { GroupsState } from './groups-state.svelte';

const group: CatalogueGroup = { instance_id: 'a'.repeat(32), group_id: ' claim /../ group ', label: 'Operators', description: 'Report administrators', revision: 1 };
let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  localStorage.clear();
  vi.unstubAllGlobals();
});

function button(label: string): HTMLButtonElement {
  const result = [...document.querySelectorAll('button')].find((entry) => entry.getAttribute('aria-label') === label || entry.textContent?.trim() === label);
  if (!result) throw new Error(`Button not found: ${label}`);
  return result;
}

function input(id: string, value: string): void {
  const field = document.getElementById(id) as HTMLInputElement;
  field.value = value;
  field.dispatchEvent(new Event('input', { bubbles: true }));
}

function renderGroups(): { api: InMemoryGroupCatalogue; state: GroupsState } {
  const api = new InMemoryGroupCatalogue([group]);
  const state = new GroupsState(api, [group]);
  const target = document.createElement('div');
  document.body.append(target);
  component = mount(GroupsManager, { target, props: { state } });
  flushSync();
  return { api, state };
}

describe('group management form wiring', () => {
  it('renders labelled group rows with accessible icon-only edit and delete actions', async (): Promise<void> => {
    renderGroups();
    expect(document.querySelector('input[type="search"]')).toBeNull();
    const list = document.querySelector('ul[aria-label="Groups"]');
    expect(list).not.toBeNull();
    expect(list?.textContent).toContain(group.label);
    expect(list?.textContent).toContain(group.description);
    expect(list?.textContent).toContain('Group ID');
    expect(list?.querySelector('code')?.textContent).toBe(group.group_id);
    expect(list?.querySelector('a[aria-label="View permissions for Operators"]')?.getAttribute('href')).toBe('/admin/access/permissions/connectors?group=%20claim%20%2F..%2F%20group%20');
    for (const verb of ['Edit', 'Delete']) {
      const action = button(`${verb} Operators`);
      expect(action.textContent?.trim()).toBe('');
      expect(action.hasAttribute('title')).toBe(false);
      expect(document.getElementById(action.getAttribute('aria-describedby') ?? '')?.textContent).toBe(`${verb} group`);
      expect(action.querySelector('svg')?.getAttribute('aria-hidden')).toBe('true');
    }
    button('Edit Operators').click();
    await tick();
    expect((document.getElementById('group-label') as HTMLInputElement).value).toBe(group.label);
    button('Cancel').click();
    await tick();
  });

  it('opens creation with a blank Group ID and no provider suggestions', async (): Promise<void> => {
    renderGroups();
    const addGroup = button('Add Group');
    expect(addGroup.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
    addGroup.click();
    await tick();
    expect(document.body.textContent).not.toContain('Groups observed from logins');
    expect(document.body.textContent).not.toContain('Browse observed groups');
    expect((document.getElementById('group-id') as HTMLInputElement).value).toBe('');
    expect(button('Save group').querySelector('svg')).toBeNull();
  });

  it.each(['Cancel', 'Close', 'Escape', 'backdrop'])('dismisses the creation modal through %s without creating a group', async (dismissal: string): Promise<void> => {
    const { api } = renderGroups();
    const creating = vi.spyOn(api, 'create');
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    button('Add Group').click();
    await tick();
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]')!;
    expect(dialog.getAttribute('aria-modal')).toBe('true');
    expect(document.getElementById(dialog.getAttribute('aria-labelledby')!)?.textContent).toBe('Create group');
    expect(dialog.querySelector('form')).not.toBeNull();
    expect((document.getElementById('group-id') as HTMLInputElement).readOnly).toBe(false);
    input('group-id', 'new-team');
    input('group-label', 'New team');
    if (dismissal === 'Escape') dialog.dispatchEvent(new Event('cancel', { cancelable: true }));
    else if (dismissal === 'backdrop') dialog.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: -10, clientY: -10 }));
    else button(dismissal).click();
    await tick();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(creating).not.toHaveBeenCalled();
  });

  it('keeps the modal and draft protected from dismissal while saving', async (): Promise<void> => {
    const { api } = renderGroups();
    let complete!: (result: CatalogueGroup) => void;
    vi.spyOn(api, 'update').mockImplementation(() => new Promise((resolve) => { complete = resolve; }));
    button('Edit Operators').click();
    await tick();
    input('group-label', 'Pending draft');
    button('Save group').click();
    await tick();
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]')!;
    expect(dialog.querySelector('fieldset')?.disabled).toBe(true);
    expect(button('Cancel').disabled).toBe(true);
    button('Close').click();
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    dialog.parentElement!.click();
    await tick();
    expect(document.querySelector('[role="dialog"]')).toBe(dialog);
    expect((document.getElementById('group-label') as HTMLInputElement).value).toBe('Pending draft');
    complete({ ...group, label: 'Pending draft', revision: 2 });
    await vi.waitFor(() => expect(document.querySelector('[role="dialog"]')).toBeNull());
  });

  it('disposes the state owned by the workspace when unmounted during a request', async (): Promise<void> => {
    const api = new InMemoryGroupCatalogue([group]);
    let complete!: (result: CatalogueGroup) => void;
    vi.spyOn(api, 'update').mockImplementation(() => new Promise((resolve) => { complete = resolve; }));
    const eligibility = vi.spyOn(GroupsState.prototype, 'canSave', 'get');
    const target = document.createElement('div');
    document.body.append(target);
    component = mount(GroupsWorkspace, { target, props: { groups: [group], catalogue: api } });
    flushSync();
    button('Edit Operators').click();
    await tick();
    input('group-label', 'Draft');
    button('Save group').click();
    await tick();
    const owned = eligibility.mock.contexts[0] as GroupsState;
    await unmount(component);
    component = undefined;
    complete({ ...group, label: 'Late response', revision: 2 });
    await tick();
    expect(document.querySelector('form')).toBeNull();
    expect(owned.groups).toEqual([group]);
    expect(owned.canSave).toBe(false);
    eligibility.mockRestore();
  });

  it('adds the saved group to the existing list', async (): Promise<void> => {
    const { api } = renderGroups();
    const list = document.querySelector('ul[aria-label="Groups"]');
    expect(list).not.toBeNull();
    button('Add Group').click();
    await tick();
    for (const id of ['group-id', 'group-label', 'group-description']) expect(document.querySelector(`label[for="${id}"]`)).not.toBeNull();
    input('group-id', ' /./new ');
    input('group-label', ' New label ');
    input('group-description', 'New description');
    button('Save group').click();
    await vi.waitFor(() => expect(document.querySelector('form')).toBeNull());
    expect(await api.list()).toContainEqual(expect.objectContaining({ group_id: ' /./new ', label: 'New label', description: 'New description', revision: 1 }));
    expect(document.querySelector('ul[aria-label="Groups"]')).toBe(list);
    expect(list?.textContent).toContain('New description');
    expect(list?.textContent).toContain(group.description);
  });
  it('keeps immutable IDs and draft fields through stale revisions and explicit retry', async (): Promise<void> => {
    const { api } = renderGroups();
    button('Edit Operators').click();
    await tick();
    const id = document.getElementById('group-id') as HTMLInputElement;
    expect(id.readOnly).toBe(true);
    expect(id.value).toBe(group.group_id);
    input('group-label', 'My draft');
    input('group-description', 'Preserved description');
    await api.update({ group_id: group.group_id, label: 'Other draft', description: '', expected_revision: 1 });
    button('Save group').click();
    await vi.waitFor(() => expect(document.querySelector('[role="dialog"] [role="alert"]')?.textContent).toContain('changed elsewhere'));
    expect((document.getElementById('group-label') as HTMLInputElement).value).toBe('My draft');
    expect(button('Save group').disabled).toBe(true);
    button('Reload latest revision').click();
    await vi.waitFor(() => expect(button('Save group').disabled).toBe(false));
    expect((document.getElementById('group-description') as HTMLTextAreaElement).value).toBe('Preserved description');
    button('Save group').click();
    await vi.waitFor(() => expect(document.querySelector('form')).toBeNull());
    expect(await api.list()).toEqual([{ ...group, label: 'My draft', description: 'Preserved description', revision: 3 }]);
  });
  it.each(['cancel', 'approve'] as const)('reviews the exact saved group in place: %s', async (decision): Promise<void> => {
    const { api, state } = renderGroups();
    const refresh = vi.spyOn(api, 'list').mockRejectedValue(new Error('offline'));
    stubDecisionLocks();
    const review = groupReview(group.group_id, group.label, group.revision);
    const outcome = decision === 'cancel'
      ? { ...review, status: 'cancelled', next_action: 'new_request' }
      : { ...review, status: 'completed', mutation: 'completed', next_action: 'none', receipt: { group_id: group.group_id, deleted: true } };
    const send = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json(review)).mockResolvedValueOnce(Response.json(outcome));
    vi.stubGlobal('fetch', send);
    button('Delete Operators').click();
    await vi.waitFor(() => button('Permanently delete group'));
    const dialog = document.querySelector('dialog[open]');
    expect(dialog?.querySelector('code')?.textContent).toBe(JSON.stringify(group.group_id));
    expect(dialog?.textContent).toContain(group.label);
    expect(dialog?.textContent).toContain('exposure overrides');
    expect(button('Add Group').disabled).toBe(true);
    const root = '/api/admin/action-reviews';
    expect(send).toHaveBeenCalledExactlyOnceWith(root, expect.objectContaining({
      method: 'POST', body: JSON.stringify({ operation: 'delete_group', group_id: group.group_id, expected_revision: group.revision })
    }));
    button(decision === 'cancel' ? 'Cancel deletion' : 'Permanently delete group').click();
    await vi.waitFor(() => expect(document.querySelector('dialog')).toBeNull());
    expect(send).toHaveBeenLastCalledWith(`${root}/${review.interaction_id}/decision`, expect.objectContaining({
      method: 'POST', body: JSON.stringify({ decision })
    }));
    expect(refresh).toHaveBeenCalledTimes(decision === 'cancel' ? 0 : 1);
    expect(state.groups).toEqual(decision === 'cancel' ? [group] : []);
    if (decision === 'approve') {
      expect(document.body.textContent).toContain('Group deleted.');
      expect(document.body.textContent).toContain('could not be refreshed');
      expect(document.body.textContent).not.toContain(group.label);
    }
  });

  it('keeps injected state ownership outside rendering', async (): Promise<void> => {
    const { api, state } = renderGroups();
    button('Edit Operators').click();
    await tick();
    let complete!: (result: CatalogueGroup) => void;
    const updating = vi.spyOn(api, 'update').mockImplementation(() => new Promise((resolve) => { complete = resolve; }));
    input('group-label', 'Draft');
    button('Save group').click();
    await tick();
    expect(document.querySelector<HTMLButtonElement>('[role="dialog"] button[type="submit"]')?.disabled).toBe(true);
    expect(updating).toHaveBeenCalledTimes(1);
    await unmount(component!);
    component = undefined;
    complete({ ...group, label: 'Late response', revision: 2 });
    await tick();
    expect(state.groups).toEqual([{ ...group, label: 'Late response', revision: 2 }]);
  });
});
