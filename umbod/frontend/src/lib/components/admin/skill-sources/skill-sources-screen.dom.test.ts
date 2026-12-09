import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { deferred, InMemorySkillSources, storedSkillSource } from '#lib/admin/skill-sources/in-memory.test-support.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { interpretSkillSourceError } from '#lib/admin/skill-sources/skill-source-state-errors.js';
import { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
import { interpretSkillSourceSyncError } from '#lib/admin/skill-sources/skill-source-sync-errors.js';
import { InMemorySkillSourceSync, previewCandidate } from '#lib/admin/skill-sources/sync.test-support.js';
import SkillSourcesScreen from './SkillSourcesScreen.svelte';

function findButton(target: HTMLElement, label: string): HTMLButtonElement | undefined {
  return [...target.querySelectorAll('button')].find((item) => (item.getAttribute('aria-label') ?? item.textContent?.trim()) === label);
}

function click(target: HTMLElement, label: string): void {
  const button = findButton(target, label);
  if (!button) throw new Error(`Missing button: ${label}`);
  flushSync(() => button.click());
}

function field(target: HTMLElement, name: string): HTMLInputElement {
  const label = [...target.querySelectorAll('label')].find((item) => item.textContent?.trim() === name);
  const input = label?.control;
  if (!(input instanceof HTMLInputElement)) throw new Error(`Missing input: ${name}`);
  return input;
}

function fill(target: HTMLElement, name: string, value: string): void {
  const input = field(target, name);
  input.value = value;
  flushSync(() => input.dispatchEvent(new Event('input', { bubbles: true })));
}

function openDialog(target: HTMLElement, title: string): HTMLDialogElement {
  const dialog = target.querySelector<HTMLDialogElement>('dialog[open]');
  if (!dialog) throw new Error('Missing open skill source dialog');
  const heading = document.getElementById(dialog.getAttribute('aria-labelledby') ?? '');
  expect(heading?.textContent).toBe(title);
  return dialog;
}

it('shows accessible icon actions and removes only the confirmed source', async (): Promise<void> => {
  const source = storedSkillSource();
  const other = { ...source, id: '00000000-0000-4000-8000-000000000002', name: 'Other skills' };
  const api = new InMemorySkillSources([source, other]);
  const pending = deferred<void>();
  const performDelete = api.delete.bind(api);
  const remove = vi.spyOn(api, 'delete').mockImplementation(async (id, command): Promise<void> => {
    await pending.promise;
    await performDelete(id, command);
  });
  const state = new SkillSourcesState(api, interpretSkillSourceError, new InMemorySkillSourceSync(), interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    const edit = findButton(target, 'Edit Team skills');
    const opener = findButton(target, 'Delete Team skills');
    expect(edit?.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
    expect(opener?.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
    click(target, 'Delete Team skills');
    let dialog = openDialog(target, 'Delete skill source?');
    expect(dialog.textContent).toContain(source.config.repository_url);
    expect(dialog.textContent).toContain('any skills published from it');
    expect(document.activeElement).toBe(findButton(dialog, 'Cancel'));
    click(dialog, 'Cancel');
    expect(remove).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(document.activeElement).toBe(opener));

    click(target, 'Delete Team skills');
    dialog = openDialog(target, 'Delete skill source?');
    click(dialog, 'Delete source');
    expect(findButton(dialog, 'Cancel')?.disabled).toBe(true);
    expect(findButton(dialog, 'Delete source')?.disabled).toBe(true);
    expect(opener?.isConnected).toBe(true);
    expect(remove).toHaveBeenCalledExactlyOnceWith(source.id, { expected_configuration_version: 1 });
    pending.resolve();

    await vi.waitFor(() => expect(target.querySelector('[role="status"]')?.textContent).toBe('Deleted Team skills.'));
    expect(target.querySelector('dialog')).toBeNull();
    expect(findButton(target, 'Delete Team skills')).toBeUndefined();
    expect(document.activeElement).toBe(findButton(target, 'Delete Other skills'));
    await expect(api.list()).resolves.toEqual([other]);
  } finally {
    pending.resolve();
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('keeps the source and focuses the inventory check when deletion returns an unrecognized 404', async (): Promise<void> => {
  const source = storedSkillSource();
  const api = new InMemorySkillSources([source]);
  vi.spyOn(api, 'delete').mockRejectedValueOnce(new HttpError(404, 'Not found', { detail: 'Not Found' }));
  const state = new SkillSourcesState(api, interpretSkillSourceError, new InMemorySkillSourceSync(), interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    click(target, 'Delete Team skills');
    const dialog = openDialog(target, 'Delete skill source?');
    click(dialog, 'Delete source');
    await vi.waitFor(() => expect(dialog.querySelector('[role="alert"]')?.textContent).toContain('Could not confirm deletion'));
    expect(document.activeElement).toBe(findButton(dialog, 'Refresh source list'));
    expect(findButton(target, 'Delete Team skills')).toBeDefined();
    expect(findButton(dialog, 'Delete source')).toBeUndefined();

    click(dialog, 'Refresh source list');
    await vi.waitFor(() => expect(document.activeElement).toBe(findButton(target, 'Delete Team skills')));
    expect(target.querySelector('dialog')).toBeNull();
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('adds a second source through the modal and reopens its saved configuration for editing', async (): Promise<void> => {
  const api = new InMemorySkillSources([{ ...storedSkillSource(), name: 'Existing skills' }]);
  const create = vi.spyOn(api, 'create').mockRejectedValueOnce(new HttpError(422, 'Untrusted upstream detail', { detail: { code: 'directory_not_found' } }));
  const sync = new InMemorySkillSourceSync();
  const preview = vi.spyOn(sync, 'preview').mockRejectedValueOnce(new HttpError(502, 'Could not load preview', null));
  const publish = vi.spyOn(sync, 'publish');
  const state = new SkillSourcesState(api, interpretSkillSourceError, sync, interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    click(target, 'New skill source');
    const dialog = openDialog(target, 'New skill source');
    expect(target.querySelector('[aria-label="Skill sources"]')?.textContent).toContain('Existing skills');
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Provider');
    expect(dialog.querySelector('form')).toBeNull();
    const provider = findButton(dialog, 'GitHub');
    expect(provider?.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
    expect(document.activeElement).toBe(provider);
    click(dialog, 'GitHub');
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Configure');
    const providerLabel = [...dialog.querySelectorAll('p')].find((item) => item.textContent?.trim() === 'GitHub');
    expect(providerLabel?.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
    await vi.waitFor(() => expect(document.activeElement).toBe(field(dialog, 'Name')));
    click(dialog, 'Save source & preview');
    await vi.waitFor(() => expect(field(dialog, 'Name').getAttribute('aria-invalid')).toBe('true'));
    fill(dialog, 'Name', '  Team skills  ');
    fill(dialog, 'Repository URL', 'https://github.com/team/skills');
    expect(dialog.textContent).not.toContain('GitHub App');
    expect(dialog.textContent).not.toContain('Connection ID');

    click(dialog, 'Check configuration');
    await vi.waitFor(() => expect(dialog.querySelector('[role="status"]')?.textContent).toBe('Repository, ref, and directory access checked.'));
    expect(create).not.toHaveBeenCalled();
    expect(preview).not.toHaveBeenCalled();

    click(dialog, 'Save source & preview');
    await vi.waitFor(() => expect(dialog.querySelector('[role="alert"]')?.textContent).toContain('Configuration not saved. Directory not found at this ref.'));
    expect(dialog.textContent).not.toContain('Untrusted upstream detail');
    expect(field(dialog, 'Name').value).toBe('  Team skills  ');
    expect(findButton(dialog, 'Refresh source list')).toBeUndefined();
    await expect(api.list()).resolves.toHaveLength(1);
    expect(preview).not.toHaveBeenCalled();

    click(dialog, 'Save source & preview');
    await vi.waitFor(() => expect(findButton(dialog, 'Retry preview')).toBeDefined());
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Review skills');
    expect(findButton(dialog, 'Continue to publish')).toBeUndefined();
    click(dialog, 'Retry preview');
    await vi.waitFor(() => expect(dialog.textContent).toContain('Added (1)'));
    expect(create).toHaveBeenCalledTimes(2);
    expect(publish).not.toHaveBeenCalled();
    click(dialog, 'Finish without publishing');
    expect(target.querySelector('dialog')).toBeNull();
    expect(target.querySelector('[aria-label="Skill sources"]')?.textContent).toContain('Existing skills');
    click(target, 'Edit Team skills');
    const editor = openDialog(target, 'Edit skill source');
    await vi.waitFor(() => expect(editor.textContent).toContain('Revision 1'));
    expect(field(editor, 'Name').value).toBe('Team skills');
    expect(document.activeElement).toBe(field(editor, 'Name'));
    expect(editor.textContent).not.toContain('GitHub App');
    expect(editor.textContent).not.toContain('Published snapshot');
    expect(findButton(editor, 'Preview sync')).toBeUndefined();
    expect(preview).toHaveBeenCalledTimes(2);
    click(editor, 'Cancel');
    expect(target.querySelector('dialog')).toBeNull();
    await vi.waitFor(() => expect(document.activeElement).toBe(findButton(target, 'Edit Team skills')));
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('reviews the skill diff before confirming publication of the exact snapshot', async (): Promise<void> => {
  const api = new InMemorySkillSources();
  const sync = new InMemorySkillSourceSync();
  const preview = vi.spyOn(sync, 'preview');
  const publish = vi.spyOn(sync, 'publish');
  const state = new SkillSourcesState(api, interpretSkillSourceError, sync, interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    click(target, 'New skill source');
    const dialog = openDialog(target, 'New skill source');
    click(dialog, 'GitHub');
    fill(dialog, 'Name', 'Team skills');
    fill(dialog, 'Repository URL', 'https://github.com/team/skills');
    click(dialog, 'Save source & preview');

    await vi.waitFor(() => expect(findButton(dialog, 'Continue to publish')).toBeDefined());
    expect(document.activeElement?.textContent).toBe('Review skills');
    expect(dialog.textContent).toContain('first');
    expect(dialog.textContent).not.toContain(previewCandidate.commit_id);
    expect(findButton(dialog, 'Publish snapshot')).toBeUndefined();

    click(dialog, 'Continue to publish');
    await vi.waitFor(() => expect(document.activeElement?.textContent).toBe('Publish snapshot'));
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Publish');
    expect(dialog.textContent).toContain(previewCandidate.commit_id);
    expect(dialog.textContent).toContain('Added (1)');
    expect(publish).not.toHaveBeenCalled();

    click(dialog, 'Back');
    expect(dialog.textContent).toContain('first');
    click(dialog, 'Continue to publish');
    expect(preview).toHaveBeenCalledTimes(1);
    click(dialog, 'Publish snapshot');
    await vi.waitFor(() => expect(dialog.textContent).toContain('Snapshot published'));
    const [saved] = await api.list();
    expect(publish).toHaveBeenCalledExactlyOnceWith(saved?.id, previewCandidate.candidate_id);
    click(dialog, 'Done');
    expect(target.querySelector('dialog')).toBeNull();
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('shows stored GitHub App access read-only and allows a Public replacement', async (): Promise<void> => {
  const source = storedSkillSource();
  const api = new InMemorySkillSources([{ ...source, config: { ...source.config, access: { type: 'github_app', connection_id: 'team_app' } } }]);
  const replace = vi.spyOn(api, 'replace');
  const state = new SkillSourcesState(api, interpretSkillSourceError, new InMemorySkillSourceSync(), interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    expect(findButton(target, 'Preview sync for Team skills')).toBeUndefined();
    click(target, 'Edit Team skills');
    const dialog = openDialog(target, 'Edit skill source');
    await vi.waitFor(() => expect(dialog.textContent).toContain('GitHub App (unsupported)'));
    expect(dialog.textContent).toContain('team_app');
    expect(dialog.querySelector('input[value="team_app"]')).toBeNull();
    expect(findButton(dialog, 'Save configuration')).toBeUndefined();
    expect(findButton(dialog, 'Preview sync')).toBeUndefined();
    const form = dialog.querySelector('form');
    if (!form) throw new Error('Missing configuration form');
    flushSync(() => form.requestSubmit());
    expect(replace).not.toHaveBeenCalled();

    click(dialog, 'Use Public access');
    expect(dialog.textContent).not.toContain('team_app');
    click(dialog, 'Save configuration');
    await vi.waitFor(() => expect(dialog.textContent).toContain('Configuration saved'));
    expect(replace).toHaveBeenCalledExactlyOnceWith(source.id, {
      name: source.name, type: 'github', expected_configuration_version: 1, config: source.config
    });
    await expect(api.get(source.id)).resolves.toMatchObject({ configuration_version: 2, config: source.config });
    click(dialog, 'Done');
    expect(findButton(target, 'Preview sync for Team skills')).toBeDefined();
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('shows an unchanged snapshot without offering publication', async (): Promise<void> => {
  const source = storedSkillSource();
  const api = new InMemorySkillSources([source]);
  const sync = new InMemorySkillSourceSync();
  sync.status = {
    configuration_version: 1,
    published: { kind: 'published', configuration_version: 1, publication_version: 1, commit_id: previewCandidate.commit_id, skill_count: 1 }
  };
  sync.candidate = { ...previewCandidate, publication_version: 1, diff: { added: [], changed: [], removed: [] } };
  const preview = vi.spyOn(sync, 'preview');
  const publish = vi.spyOn(sync, 'publish');
  const state = new SkillSourcesState(api, interpretSkillSourceError, sync, interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    click(target, 'Preview sync for Team skills');
    const dialog = openDialog(target, 'Review snapshot');
    await vi.waitFor(() => expect(dialog.textContent).toContain('No changes since the published snapshot.'));
    expect(preview).toHaveBeenCalledExactlyOnceWith(source.id, { expected_configuration_version: 1 });
    expect(findButton(dialog, 'Publish snapshot')).toBeUndefined();
    expect(publish).not.toHaveBeenCalled();
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('reviews the saved source in a separate modal and requires explicit removal before publishing', async (): Promise<void> => {
  const source = { ...storedSkillSource(), configuration_version: 2 };
  const api = new InMemorySkillSources([source]);
  const sync = new InMemorySkillSourceSync();
  sync.status = {
    configuration_version: 2,
    published: { kind: 'published', configuration_version: 1, publication_version: 1, commit_id: 'old-commit', skill_count: 1 }
  };
  sync.candidate = {
    ...previewCandidate, configuration_version: 2, publication_version: 1, skill_count: 0,
    diff: { added: [], changed: [], removed: ['obsolete-skill'] }
  };
  const publish = vi.spyOn(sync, 'publish');
  const state = new SkillSourcesState(api, interpretSkillSourceError, sync, interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    const opener = findButton(target, 'Preview sync for Team skills');
    expect(opener?.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
    click(target, 'Preview sync for Team skills');
    let dialog = openDialog(target, 'Review snapshot');
    await vi.waitFor(() => expect(dialog.textContent).toContain('0 skills found'));
    expect(dialog.querySelector('form')).toBeNull();
    expect(dialog.textContent).toContain('from a previous configuration revision');
    expect(dialog.textContent).toContain(previewCandidate.commit_id);
    expect(dialog.querySelector('time')?.dateTime).toBe('2026-07-14T12:34:56.000Z');
    expect(dialog.textContent).toContain('Removed (1)');
    expect(dialog.textContent).toContain('obsolete-skill');
    expect(dialog.textContent).toContain('will remove all previously published skills');
    expect(findButton(dialog, 'Publish snapshot')).toBeUndefined();
    click(dialog, 'Close');
    await vi.waitFor(() => expect(document.activeElement).toBe(opener));
    expect(publish).not.toHaveBeenCalled();

    click(target, 'Preview sync for Team skills');
    dialog = openDialog(target, 'Review snapshot');
    await vi.waitFor(() => expect(findButton(dialog, 'Publish and remove all skills')).toBeDefined());
    click(dialog, 'Publish and remove all skills');
    await vi.waitFor(() => expect(target.textContent).toContain('Published snapshot for Team skills.'));
    expect(target.querySelector('dialog')).toBeNull();
    expect(publish).toHaveBeenCalledExactlyOnceWith(source.id, previewCandidate.candidate_id);
    await vi.waitFor(() => expect(document.activeElement).toBe(opener));
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});
