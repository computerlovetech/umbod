import { afterEach, expect, test, vi } from 'vitest';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import { mount, tick, unmount } from 'svelte';
import NamespaceWorkspaceTestHarness from './NamespaceWorkspaceTestHarness.test-support.svelte';
import { NamespaceManagementState } from './namespace-management-state.svelte';
import { InMemoryNamespaceAdministration } from '../../../../../tests/support/filesystem/in-memory-namespace-administration';
import type { SharedNamespace } from '#lib/admin/filesystem/domain/namespaces.js';
import { namespaceReview } from '#lib/components/deletion-review/review.test-support.js';
import { stubDecisionLocks } from '#lib/components/standalone-setup/decision-locks.test-support.js';

let component: ReturnType<typeof mount> | undefined;
let state: NamespaceManagementState | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  state?.dispose();
  component = undefined;
  state = undefined;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  document.body.replaceChildren();
});

function button(label: string, scope: ParentNode = document): HTMLButtonElement {
  const result = [...scope.querySelectorAll('button')].find((entry) => entry.getAttribute('aria-label') === label || entry.textContent?.trim() === label);
  if (!result) throw new Error(`Button not found: ${label}`);
  return result;
}

function dialog(): HTMLDialogElement {
  const result = document.querySelector<HTMLDialogElement>('dialog');
  if (!result) throw new Error('Namespace dialog not found');
  return result;
}

function nameInput(): HTMLInputElement {
  const result = dialog().querySelector<HTMLInputElement>('input[name="namespace_name"]');
  if (!result) throw new Error('Namespace name input not found');
  return result;
}

function descriptionInput(): HTMLTextAreaElement {
  const result = dialog().querySelector<HTMLTextAreaElement>('textarea[name="namespace_description"]');
  if (!result) throw new Error('Namespace description input not found');
  return result;
}

function changeDescription(description: string): void {
  const input = descriptionInput();
  input.value = description;
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

function changeName(name: string): void {
  const input = nameInput();
  input.value = name;
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

async function renderNamespaces(api: InMemoryNamespaceAdministration): Promise<void> {
  state = new NamespaceManagementState(api);
  await state.load();
  component = mount(NamespaceWorkspaceTestHarness, { target: document.body, props: { state } });
  await tick();
}

test('shows an empty list and a labelled creation action in the page header', async (): Promise<void> => {
  await renderNamespaces(new InMemoryNamespaceAdministration([]));
  expect(document.querySelector('ul[aria-label="Shared namespaces"]')?.textContent).toContain('No shared namespaces');
  expect(document.body.textContent).not.toContain('Save permissions');
  const add = button('Add Namespace');
  expect(add.textContent?.trim()).toBe('Add Namespace');
  expect(document.querySelector('section[aria-labelledby="group-permissions-title"] header button')).toBe(add);
  expect(document.querySelector('[aria-label="Namespace management"] button')).toBeNull();
  expect(add.querySelector('svg')?.getAttribute('aria-hidden')).toBe('true');
});

test('creates and edits namespace metadata in feature-local modals without granting access', async (): Promise<void> => {
  const api = new InMemoryNamespaceAdministration([]);
  await renderNamespaces(api);
  button('Add Namespace').click();
  await tick();
  expect(dialog().getAttribute('aria-modal')).toBe('true');
  expect(dialog().querySelector('h2')?.textContent).toBe('New namespace');
  expect(dialog().querySelectorAll('input')).toHaveLength(1);
  expect(descriptionInput().required).toBe(false);
  expect(dialog().querySelector(`label[for="${descriptionInput().id}"]`)?.textContent).toBe('Description (optional)');
  expect(descriptionInput().getAttribute('rows')).toBe('4');
  expect(nameInput().type).toBe('text');
  expect(nameInput().autocomplete).toBe('off');
  expect(nameInput().getAttribute('data-1p-ignore')).toBe('true');
  expect(dialog().querySelector('form[aria-label="Namespace"]')).not.toBeNull();
  expect(dialog().querySelector('input[type="radio"]')).toBeNull();
  changeName('Research');
  changeDescription('<img src=x onerror=alert(1)>\nRead first');
  await tick();
  button('Create namespace').click();
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  expect(await api.list()).toMatchObject([{ name: 'Research', revision: 1, groups: [] }]);
  expect(document.querySelector('.namespace-description')?.textContent).toBe('<img src=x onerror=alert(1)>\nRead first');
  expect(document.querySelector('.namespace-description img')).toBeNull();

  button('Edit Research').click();
  await tick();
  expect(dialog().querySelector('h2')?.textContent).toBe('Edit namespace');
  expect(nameInput().value).toBe('Research');
  expect(descriptionInput().value).toBe('<img src=x onerror=alert(1)>\nRead first');
  expect(nameInput().type).toBe('text');
  expect(nameInput().autocomplete).toBe('off');
  expect(nameInput().getAttribute('data-1p-ignore')).toBe('true');
  expect(dialog().querySelector('input[type="radio"]')).toBeNull();
  changeName('Archives');
  changeDescription('');
  await tick();
  button('Save changes').click();
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  expect(await api.list()).toMatchObject([{ name: 'Archives', revision: 2, groups: [] }]);
  expect(button('Edit Archives')).toBeDefined();
  expect((await api.list())[0].description).toBe('');
  expect(document.querySelector('.namespace-description')).toBeNull();
  expect(document.querySelector('a[href^="/files"]')).toBeNull();
});

test('offers namespace creation but not group assignment in the metadata list', async (): Promise<void> => {
  const api = new InMemoryNamespaceAdministration([]);
  await api.create({ name: 'Research' });
  await renderNamespaces(api);
  expect(document.querySelector('input[type="radio"]')).toBeNull();
  expect(button('Add Namespace').disabled).toBe(false);
  button('Add Namespace').click();
  await tick();
  changeName('Archives');
  await tick();
  button('Create namespace').click();
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  expect(await api.list()).toHaveLength(2);
});

test.each(['Cancel', 'Close', 'Escape', 'backdrop'])('dismisses creation through %s and discards the unsaved name', async (dismissal: string): Promise<void> => {
  const api = new InMemoryNamespaceAdministration([]);
  const create = vi.spyOn(api, 'create');
  await renderNamespaces(api);
  button('Add Namespace').click();
  await tick();
  changeName('Discarded draft');
  changeDescription('Discarded description');
  if (dismissal === 'Escape') dialog().dispatchEvent(new Event('cancel', { cancelable: true }));
  else if (dismissal === 'backdrop') dialog().dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: -10, clientY: -10 }));
  else button(dismissal).click();
  await tick();
  expect(document.querySelector('dialog')).toBeNull();
  expect(create).not.toHaveBeenCalled();
  button('Add Namespace').click();
  await tick();
  expect(nameInput().value).toBe('');
  expect(descriptionInput().value).toBe('');
  expect(button('Create namespace').disabled).toBe(true);
});

test('protects the name modal against dismissal and duplicate submission while saving', async (): Promise<void> => {
  const api = new InMemoryNamespaceAdministration([]);
  const pending = Promise.withResolvers<SharedNamespace>();
  const create = vi.spyOn(api, 'create').mockReturnValue(pending.promise);
  await renderNamespaces(api);
  button('Add Namespace').click();
  await tick();
  changeName('Pending namespace');
  changeDescription('Pending description');
  await tick();
  button('Create namespace').click();
  await tick();
  const modal = dialog();
  expect(modal.querySelector('fieldset')?.disabled).toBe(true);
  expect(button('Cancel').disabled).toBe(true);
  expect(button('Close').disabled).toBe(true);
  button('Close').click();
  modal.dispatchEvent(new Event('cancel', { cancelable: true }));
  modal.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: -10, clientY: -10 }));
  modal.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  await tick();
  expect(dialog()).toBe(modal);
  expect(nameInput().value).toBe('Pending namespace');
  expect(descriptionInput().value).toBe('Pending description');
  expect(descriptionInput().closest('fieldset')?.disabled).toBe(true);
  expect(create).toHaveBeenCalledTimes(1);
  pending.resolve({ id: crypto.randomUUID(), root_node_id: crypto.randomUUID(), name: 'Saved namespace', description: '', root_revision: 1, revision: 1, groups: [] });
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  expect(button('Edit Saved namespace')).toBeDefined();
});

test('explains a duplicate global namespace name without creating a group-specific copy', async (): Promise<void> => {
  const api = new InMemoryNamespaceAdministration([]);
  await api.create({ name: 'Research' });
  await renderNamespaces(api);
  button('Add Namespace').click();
  await tick();
  changeName('Research');
  await tick();
  button('Create namespace').click();
  await afterPendingUpdates(() => expect(dialog().querySelector('[role="alert"]')?.textContent).toBe('A shared namespace with this name already exists.'));
  expect(nameInput().value).toBe('Research');
  expect(await api.list()).toHaveLength(1);
  button('Cancel').click();
  await tick();
  expect(document.querySelector('dialog')).toBeNull();
});

test('retains the modal and name after a failed save', async (): Promise<void> => {
  const api = new InMemoryNamespaceAdministration([]);
  vi.spyOn(api, 'create').mockRejectedValue(new Error('Unavailable'));
  await renderNamespaces(api);
  button('Add Namespace').click();
  await tick();
  changeName('Retry draft');
  await tick();
  button('Create namespace').click();
  await afterPendingUpdates(() => expect(dialog().querySelector('[role="alert"]')?.textContent).toBe('Could not save shared namespace.'));
  expect(nameInput().value).toBe('Retry draft');
  expect(button('Create namespace').disabled).toBe(false);
});

test('refreshes a rename conflict without replacing another group’s existing access', async (): Promise<void> => {
  const api = new InMemoryNamespaceAdministration([]);
  const initial = api.seed({ name: 'Research', groups: [{ group_id: 'readers', access: 'read_write' }] });
  await renderNamespaces(api);
  button('Edit Research').click();
  await tick();
  changeName('My draft');
  changeDescription('My description');
  await api.update(initial.id, { name: 'Concurrent change', description: 'Concurrent description', expected_root_revision: 1, expected_revision: 1 });
  await tick();
  button('Save changes').click();
  await afterPendingUpdates(() => expect(dialog().querySelector('[role="alert"]')?.textContent).toContain('Namespace changed'));
  expect(button('Save changes').disabled).toBe(true);
  button('Refresh revision').click();
  await afterPendingUpdates(() => expect(button('Save changes').disabled).toBe(false));
  expect(nameInput().value).toBe('My draft');
  expect(descriptionInput().value).toBe('My description');
  button('Save changes').click();
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  expect(await api.list()).toMatchObject([{ name: 'My draft', description: 'My description', root_revision: 3, revision: 3, groups: [{ group_id: 'readers', access: 'read_write' }] }]);
});

test.each(['approve', 'cancel', 'stale', 'refresh failure'] as const)('reviews the saved namespace and refreshes only on completion or drift: %s', async (outcome): Promise<void> => {
  stubDecisionLocks();
  const api = new InMemoryNamespaceAdministration([]);
  const entry = api.seed({ name: 'Research', groups: [{ group_id: 'readers', access: 'read' }] });
  const target = await api.update(entry.id, { name: entry.name, expected_revision: 1 });
  await api.create({ name: 'Archives' });
  await renderNamespaces(api);
  const list = vi.spyOn(api, 'list');
  const review = namespaceReview(target.id, target.name, target.revision, target.root_revision);
  const decision = outcome === 'cancel' ? 'cancel' : 'approve';
  const response = Promise.withResolvers<Response>();
  const send = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json(review)).mockReturnValueOnce(response.promise);
  vi.stubGlobal('fetch', send);
  const trigger = button('Delete namespace: Research');
  trigger.click();
  await vi.waitFor(() => button('Permanently delete namespace'));
  expect(dialog().textContent).toContain(target.id);
  expect(dialog().textContent).toContain(review.consequences[0]);
  expect(send).toHaveBeenCalledExactlyOnceWith('/api/admin/action-reviews', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ operation: 'delete_namespace', namespace_id: target.id, expected_revision: 2, expected_root_revision: 1 })
  }));
  button(decision === 'cancel' ? 'Cancel deletion' : 'Permanently delete namespace').click();
  await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2));
  expect(send).toHaveBeenLastCalledWith(`/api/admin/action-reviews/${review.interaction_id}/decision`, expect.objectContaining({
    method: 'POST', body: JSON.stringify({ decision })
  }));
  expect(button('Close').disabled).toBe(true);
  expect(trigger.disabled).toBe(true);
  if (outcome === 'stale') {
    await api.update(target.id, { name: 'Updated', description: 'New', expected_revision: 2, expected_root_revision: 1 });
  }
  if (outcome === 'refresh failure') list.mockRejectedValueOnce(new Error('Unavailable'));
  const result = outcome === 'approve' || outcome === 'refresh failure'
    ? { status: 'completed', mutation: 'completed', next_action: 'none', receipt: { namespace_id: target.id, deleted: true } }
    : { next_action: 'new_request', ...(outcome === 'cancel' ? { status: 'cancelled' } : { status: 'stale', rejection: 'namespace_root_revision_conflict' }) };
  response.resolve(Response.json({ ...review, ...result }));
  await vi.waitFor(() => expect(document.querySelector('dialog')).toBeNull());
  expect(list).toHaveBeenCalledTimes(outcome === 'cancel' ? 0 : 1);
  if (outcome === 'refresh failure') {
    expect(document.body.textContent).toContain('Namespace deleted. Could not reload shared namespaces.');
    expect(document.querySelector('button[aria-label="Delete namespace: Research"]')).toBeNull();
    return;
  }
  expect(button('Delete namespace: Archives')).toBeDefined();
  if (outcome === 'cancel') expect(document.activeElement).toBe(trigger);
  else expect(document.querySelector('button[aria-label="Delete namespace: Research"]')).toBeNull();
  if (outcome === 'stale') {
    expect(document.body.textContent).toContain('Namespace root or description changed');
    send.mockResolvedValueOnce(Response.json({ ...namespaceReview(target.id, 'Updated', 3, 2), interaction_id: crypto.randomUUID() }));
    button('Delete namespace: Updated').click();
    await vi.waitFor(() => button('Permanently delete namespace'));
    expect(send.mock.calls[2][1]?.body).toBe(JSON.stringify({
      operation: 'delete_namespace', namespace_id: target.id, expected_revision: 3, expected_root_revision: 2
    }));
  }
});


test.each([
  ['namespace_not_empty', 'still contains files or folders'],
  ['namespace_active_uploads', 'has active uploads']
])('keeps the namespace and explains the %s blocker', async (code: string, message: string): Promise<void> => {
  const api = new InMemoryNamespaceAdministration([]);
  await api.create({ name: 'Research' });
  await renderNamespaces(api);
  vi.stubGlobal('fetch', vi.fn<typeof fetch>().mockResolvedValue(Response.json({ detail: { code } }, { status: 409 })));
  button('Delete namespace: Research').click();
  await vi.waitFor(() => expect(dialog().textContent).toContain(message));
  button('Close').click();
  await tick();
  expect(button('Delete namespace: Research').disabled).toBe(false);
});

test('shows namespace loading failures with reload outside the name modal', async (): Promise<void> => {
  const api = new InMemoryNamespaceAdministration([]);
  vi.spyOn(api, 'list').mockRejectedValueOnce(new Error('Unavailable'));
  await renderNamespaces(api);
  expect(document.querySelector('[role="alert"]')?.textContent).toBe('Could not load shared namespaces.');
  expect(document.querySelector('dialog')).toBeNull();
  button('Add Namespace').click();
  await tick();
  button('Cancel').click();
  await tick();
  expect(document.body.textContent).not.toContain('No shared namespaces');
  button('Reload namespaces').click();
  await afterPendingUpdates(() => expect(document.querySelector('[role="alert"]')).toBeNull());
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('No shared namespaces'));
});
