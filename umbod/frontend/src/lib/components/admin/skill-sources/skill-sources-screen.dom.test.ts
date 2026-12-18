import { flushSync, mount, unmount } from 'svelte';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import { expect, it, vi } from 'vitest';
import { deferred, githubDescriptor, InMemorySkillSources, storedSkillSource } from '#lib/admin/skill-sources/in-memory.test-support.js';
import { GitHubAppConnectionsState } from '#lib/admin/skill-sources/github-app-connections-state.svelte.js';
import { InMemoryGitHubAppConnections, storedGitHubAppConnection } from '#lib/admin/skill-sources/github-app-connections.test-support.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { interpretSkillSourceError } from '#lib/admin/skill-sources/skill-source-state-errors.js';
import { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
import { interpretSkillSourceSyncError } from '#lib/admin/skill-sources/skill-source-sync-errors.js';
import { InMemorySkillSourceSync, previewCandidate } from '#lib/admin/skill-sources/sync.test-support.js';
import SkillSourcesScreen from './SkillSourcesScreen.svelte';

function findButton(target: HTMLElement, label: string): HTMLButtonElement | undefined {
  return [...target.querySelectorAll('button')].find((item) => {
    const labelledBy = item.getAttribute('aria-labelledby');
    const labelledText = labelledBy ? document.getElementById(labelledBy)?.textContent?.trim() : undefined;
    return (labelledText ?? item.getAttribute('aria-label') ?? item.textContent?.trim()) === label;
  });
}

function click(target: HTMLElement, label: string): void {
  const button = findButton(target, label);
  if (!button) throw new Error(`Missing button: ${label}`);
  flushSync(() => button.click());
}

function labelledControl(target: HTMLElement, name: string): HTMLElement | null | undefined {
  return [...target.querySelectorAll('label')].find((item) => item.textContent?.trim() === name)?.control;
}

function field(target: HTMLElement, name: string): HTMLInputElement {
  const input = labelledControl(target, name);
  if (!(input instanceof HTMLInputElement)) throw new Error(`Missing input: ${name}`);
  return input;
}

function fill(target: HTMLElement, name: string, value: string): void {
  const input = labelledControl(target, name);
  if (!(input instanceof HTMLInputElement || input instanceof HTMLTextAreaElement)) throw new Error(`Missing field: ${name}`);
  input.value = value;
  flushSync(() => input.dispatchEvent(new Event('input', { bubbles: true })));
}

function mountScreen(target: HTMLElement, state: SkillSourcesState, connections: GitHubAppConnectionsState = new GitHubAppConnectionsState(new InMemoryGitHubAppConnections([]))): ReturnType<typeof SkillSourcesScreen> {
  return mount(SkillSourcesScreen, { target, props: { state, connections } });
}

function selector(dialog: HTMLDialogElement, name: string): HTMLButtonElement {
  const control = labelledControl(dialog, name);
  if (!(control instanceof HTMLButtonElement)) throw new Error(`Missing ${name} selector`);
  return control;
}

function chooseOption(dialog: HTMLDialogElement, name: string, label: string): void {
  flushSync(() => selector(dialog, name).click());
  const option = [...dialog.querySelectorAll<HTMLElement>('[role="option"]')].find((item) => item.textContent?.trim().startsWith(label));
  if (!option) throw new Error(`Missing ${name} option: ${label}`);
  flushSync(() => option.click());
}

function chooseAccess(dialog: HTMLDialogElement, label: string): void {
  chooseOption(dialog, 'Access', label);
}

function openDialog(target: HTMLElement, title: string): HTMLDialogElement {
  const dialog = target.querySelector<HTMLDialogElement>('dialog[open]');
  if (!dialog) throw new Error('Missing open skill source dialog');
  const heading = document.getElementById(dialog.getAttribute('aria-labelledby') ?? '');
  expect(heading?.textContent).toBe(title);
  return dialog;
}

it('shows future sources without actions and only the advertised GitHub workflows', async (): Promise<void> => {
  const api = new InMemorySkillSources([storedSkillSource(), {
    type: 'unsupported', provider: 'future', id: crypto.randomUUID(), configuration_version: 2, name: 'External skills'
  }]);
  vi.spyOn(api, 'listTypes').mockResolvedValue([{ ...githubDescriptor(), supported_operations: ['sync'] }]);
  const state = new SkillSourcesState(api, interpretSkillSourceError, new InMemorySkillSourceSync(), interpretSkillSourceSyncError);
  const target = document.createElement('div');
  const screen = mountScreen(target, state);
  try {
    await state.refreshList();
    flushSync();
    expect(target.textContent).toContain('External skills');
    expect(target.textContent).toContain('Unsupported source · future');
    expect(findButton(target, 'Preview sync for Team skills')).toBeDefined();
    expect(findButton(target, 'Preview sync for External skills')).toBeUndefined();
    expect(findButton(target, 'New skill source')).toBeUndefined();
    expect(findButton(target, 'Delete Team skills')).toBeUndefined();
    expect(findButton(target, 'Edit Team skills')).toBeUndefined();
  } finally {
    state.dispose();
    await unmount(screen);
  }
});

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
  const screen = mountScreen(target, state);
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
    await afterPendingUpdates(() => expect(document.activeElement).toBe(opener));

    click(target, 'Delete Team skills');
    dialog = openDialog(target, 'Delete skill source?');
    click(dialog, 'Delete source');
    expect(findButton(dialog, 'Cancel')?.disabled).toBe(true);
    expect(findButton(dialog, 'Delete source')?.disabled).toBe(true);
    expect(opener?.isConnected).toBe(true);
    expect(remove).toHaveBeenCalledExactlyOnceWith(source.id, { expected_configuration_version: 1 });
    pending.resolve();

    await afterPendingUpdates(() => expect(target.querySelector('[role="status"]')?.textContent).toBe('Deleted Team skills.'));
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
  const screen = mountScreen(target, state);
  try {
    await state.refreshList();
    flushSync();
    click(target, 'Delete Team skills');
    const dialog = openDialog(target, 'Delete skill source?');
    click(dialog, 'Delete source');
    await afterPendingUpdates(() => expect(dialog.querySelector('[role="alert"]')?.textContent).toContain('Could not confirm deletion'));
    expect(document.activeElement).toBe(findButton(dialog, 'Refresh source list'));
    expect(findButton(target, 'Delete Team skills')).toBeDefined();
    expect(findButton(dialog, 'Delete source')).toBeUndefined();

    click(dialog, 'Refresh source list');
    await afterPendingUpdates(() => expect(document.activeElement).toBe(findButton(target, 'Delete Team skills')));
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
  const connectionsApi = new InMemoryGitHubAppConnections([]);
  const listConnections = vi.spyOn(connectionsApi, 'list').mockRejectedValue(new Error('Inventory unavailable'));
  const connections = new GitHubAppConnectionsState(connectionsApi);
  const screen = mountScreen(target, state, connections);
  try {
    await state.refreshList();
    flushSync();
    expect(findButton(target, 'GitHub App connections')).toBeUndefined();
    click(target, 'New skill source');
    const dialog = openDialog(target, 'New skill source');
    expect(target.querySelector('[aria-label="Skill sources"]')?.textContent).toContain('Existing skills');
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Source type');
    expect(dialog.querySelector('form')).toBeNull();
    const publicChoice = findButton(dialog, 'GitHub Public');
    const appChoice = findButton(dialog, 'GitHub App');
    expect(publicChoice?.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
    expect(document.getElementById(publicChoice?.getAttribute('aria-describedby') ?? '')?.textContent).toContain('no credentials needed');
    expect(document.getElementById(appChoice?.getAttribute('aria-describedby') ?? '')?.textContent).toContain('private repositories');
    expect(document.activeElement).toBe(publicChoice);
    click(dialog, 'GitHub Public');
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Configure source');
    expect(dialog.querySelector('[aria-label="Setup progress"]')?.textContent).not.toContain('Connect GitHub App');
    await afterPendingUpdates(() => expect(document.activeElement).toBe(field(dialog, 'Name')));
    click(dialog, 'Save source & preview');
    await afterPendingUpdates(() => expect(field(dialog, 'Name').getAttribute('aria-invalid')).toBe('true'));
    fill(dialog, 'Name', '  Team skills  ');
    fill(dialog, 'Repository URL', 'https://github.com/team/skills');
    expect(labelledControl(dialog, 'Access')).toBeUndefined();
    expect(labelledControl(dialog, 'Connection')).toBeUndefined();
    click(dialog, 'Back');
    await afterPendingUpdates(() => expect(document.activeElement).toBe(findButton(dialog, 'GitHub Public')));
    click(dialog, 'GitHub Public');
    expect(field(dialog, 'Name').value).toBe('  Team skills  ');
    expect(field(dialog, 'Repository URL').value).toBe('https://github.com/team/skills');
    expect(listConnections).not.toHaveBeenCalled();

    click(dialog, 'Check configuration');
    await afterPendingUpdates(() => expect(dialog.querySelector('[role="status"]')?.textContent).toBe('Repository, ref, and directory access checked.'));
    expect(create).not.toHaveBeenCalled();
    expect(preview).not.toHaveBeenCalled();

    click(dialog, 'Save source & preview');
    await afterPendingUpdates(() => expect(dialog.querySelector('[role="alert"]')?.textContent).toContain('Configuration not saved. Directory not found at this ref.'));
    expect(dialog.textContent).not.toContain('Untrusted upstream detail');
    expect(field(dialog, 'Name').value).toBe('  Team skills  ');
    expect(findButton(dialog, 'Refresh source list')).toBeUndefined();
    await expect(api.list()).resolves.toHaveLength(1);
    expect(preview).not.toHaveBeenCalled();

    click(dialog, 'Save source & preview');
    await afterPendingUpdates(() => expect(findButton(dialog, 'Retry preview')).toBeDefined());
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Review skills');
    expect(findButton(dialog, 'Continue to publish')).toBeUndefined();
    click(dialog, 'Retry preview');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('Added (1)'));
    expect(create).toHaveBeenCalledTimes(2);
    expect(publish).not.toHaveBeenCalled();
    click(dialog, 'Finish without publishing');
    expect(target.querySelector('dialog')).toBeNull();
    expect(target.querySelector('[aria-label="Skill sources"]')?.textContent).toContain('Existing skills');
    click(target, 'Edit Team skills');
    const editor = openDialog(target, 'Edit skill source');
    await afterPendingUpdates(() => expect(editor.textContent).toContain('Revision 1'));
    expect(field(editor, 'Name').value).toBe('Team skills');
    expect(document.activeElement).toBe(field(editor, 'Name'));
    expect(labelledControl(editor, 'Access')?.textContent).toContain('Public');
    expect(editor.textContent).not.toContain('Published snapshot');
    expect(findButton(editor, 'Preview sync')).toBeUndefined();
    expect(preview).toHaveBeenCalledTimes(2);
    expect(listConnections).not.toHaveBeenCalled();
    expect(create).toHaveBeenLastCalledWith({ name: '  Team skills  ', type: 'github', config: {
      repository_url: 'https://github.com/team/skills', ref: 'main', directory: '.', access: { type: 'public' }
    } });
    click(editor, 'Cancel');
    expect(target.querySelector('dialog')).toBeNull();
    await afterPendingUpdates(() => expect(document.activeElement).toBe(findButton(target, 'Edit Team skills')));
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('creates and preselects a GitHub App connection in the same wizard before review and explicit publication', async (): Promise<void> => {
  const api = new InMemorySkillSources();
  const create = vi.spyOn(api, 'create');
  const sync = new InMemorySkillSourceSync();
  const preview = vi.spyOn(sync, 'preview');
  const publish = vi.spyOn(sync, 'publish');
  const state = new SkillSourcesState(api, interpretSkillSourceError, sync, interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const connectionsApi = new InMemoryGitHubAppConnections([]);
  const listConnections = vi.spyOn(connectionsApi, 'list').mockRejectedValueOnce(new Error('Inventory unavailable'));
  const createConnection = vi.spyOn(connectionsApi, 'create')
    .mockRejectedValueOnce(new HttpError(422, 'Untrusted key', { detail: { code: 'access_denied', issues: [{ message: 'test PEM' }] } }))
    .mockRejectedValueOnce(new Error('Lost response'));
  const connections = new GitHubAppConnectionsState(connectionsApi);
  const screen = mountScreen(target, state, connections);
  try {
    await state.refreshList();
    flushSync();
    click(target, 'New skill source');
    const dialog = openDialog(target, 'New skill source');
    expect(listConnections).not.toHaveBeenCalled();
    click(dialog, 'GitHub App');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('Could not load GitHub App connections.'));
    expect(document.activeElement?.textContent).toBe('Connect GitHub App');
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Connect GitHub App');
    expect(findButton(dialog, 'Continue')?.disabled).toBe(true);
    click(dialog, 'Retry loading connections');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('No GitHub App connections yet.'));
    click(dialog, 'New connection');
    expect(target.querySelectorAll('dialog[open]')).toHaveLength(1);
    fill(dialog, 'Name', storedGitHubAppConnection.name);
    fill(dialog, 'Repository URL', storedGitHubAppConnection.repository_url);
    fill(dialog, 'Repository ID', '10');
    fill(dialog, 'App ID', '20');
    fill(dialog, 'Installation ID', '30');
    fill(dialog, 'Private key (PEM)', 'test PEM');
    click(dialog, 'Create connection');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('GitHub denied access.'));
    expect(dialog.textContent).not.toContain('test PEM');
    expect(labelledControl(dialog, 'Private key (PEM)')).toHaveProperty('value', '');
    expect(field(dialog, 'Repository URL').value).toBe(storedGitHubAppConnection.repository_url);

    fill(dialog, 'Private key (PEM)', 'test PEM');
    click(dialog, 'Create connection');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('Could not confirm the change.'));
    expect(findButton(dialog, 'Create connection')?.disabled).toBe(true);
    expect(labelledControl(dialog, 'Private key (PEM)')).toHaveProperty('value', '');
    click(dialog, 'Check connection inventory');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('No saved connections.'));
    expect(findButton(dialog, 'Create connection')?.disabled).toBe(false);
    expect(field(dialog, 'Repository URL').value).toBe(storedGitHubAppConnection.repository_url);

    fill(dialog, 'Private key (PEM)', 'test PEM');
    click(dialog, 'Create connection');
    await afterPendingUpdates(() => expect(labelledControl(dialog, storedGitHubAppConnection.name)).toHaveProperty('checked', true));
    expect(labelledControl(dialog, 'Private key (PEM)')).toBeUndefined();
    expect(createConnection).toHaveBeenLastCalledWith({
      name: storedGitHubAppConnection.name, repository_url: storedGitHubAppConnection.repository_url,
      repository_id: 10, app_id: 20, installation_id: 30, private_key: 'test PEM'
    }, expect.any(AbortSignal));
    expect(create).not.toHaveBeenCalled();
    expect(preview).not.toHaveBeenCalled();
    click(dialog, 'Continue');
    expect(field(dialog, 'Repository URL').value).toBe(storedGitHubAppConnection.repository_url);
    expect(field(dialog, 'Repository URL').readOnly).toBe(true);
    expect(labelledControl(dialog, 'Access')).toBeUndefined();
    fill(dialog, 'Name', 'Team skills');
    click(dialog, 'Back');
    expect(labelledControl(dialog, storedGitHubAppConnection.name)).toHaveProperty('checked', true);
    click(dialog, 'Back');
    await afterPendingUpdates(() => expect(document.activeElement).toBe(findButton(dialog, 'GitHub App')));
    click(dialog, 'GitHub App');
    expect(findButton(dialog, 'Continue')?.disabled).toBe(true);
    const savedConnection = labelledControl(dialog, storedGitHubAppConnection.name);
    if (!(savedConnection instanceof HTMLInputElement)) throw new Error('Missing saved connection choice');
    flushSync(() => savedConnection.click());
    click(dialog, 'Continue');
    expect(field(dialog, 'Name').value).toBe('Team skills');
    expect(create).not.toHaveBeenCalled();
    click(dialog, 'Save source & preview');

    await afterPendingUpdates(() => expect(findButton(dialog, 'Continue to publish')).toBeDefined());
    expect(create).toHaveBeenCalledExactlyOnceWith({
      name: 'Team skills', type: 'github',
      config: { repository_url: storedGitHubAppConnection.repository_url, ref: 'main', directory: '.', access: { type: 'github_app', connection_id: storedGitHubAppConnection.id } }
    });
    expect(document.activeElement?.textContent).toBe('Review skills');
    expect(dialog.textContent).toContain('first');
    expect(dialog.textContent).not.toContain(previewCandidate.commit_id);
    expect(findButton(dialog, 'Publish snapshot')).toBeUndefined();

    click(dialog, 'Continue to publish');
    await afterPendingUpdates(() => expect(document.activeElement?.textContent).toBe('Publish snapshot'));
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Publish');
    expect(dialog.textContent).toContain(previewCandidate.commit_id);
    expect(dialog.textContent).toContain('Added (1)');
    expect(publish).not.toHaveBeenCalled();

    click(dialog, 'Back');
    expect(dialog.textContent).toContain('first');
    click(dialog, 'Continue to publish');
    expect(preview).toHaveBeenCalledTimes(1);
    click(dialog, 'Publish snapshot');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('Snapshot published'));
    const [saved] = await api.list();
    expect(publish).toHaveBeenCalledExactlyOnceWith(saved?.id, previewCandidate.candidate_id);
    click(dialog, 'Done');
    expect(target.querySelector('dialog')).toBeNull();
    await afterPendingUpdates(() => expect(document.activeElement).toBe(findButton(target, 'New skill source')));
  } finally {
    connections.dispose();
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('preserves an unmatched saved alias until an administrator explicitly switches to Public access', async (): Promise<void> => {
  const source = storedSkillSource();
  const api = new InMemorySkillSources([{ ...source, config: { ...source.config, access: { type: 'github_app', connection_id: 'team_app' } } }]);
  const replace = vi.spyOn(api, 'replace');
  const state = new SkillSourcesState(api, interpretSkillSourceError, new InMemorySkillSourceSync(), interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const connections = new GitHubAppConnectionsState(new InMemoryGitHubAppConnections([storedGitHubAppConnection]));
  const screen = mountScreen(target, state, connections);
  try {
    await state.refreshList();
    flushSync();
    click(target, 'Edit Team skills');
    const dialog = openDialog(target, 'Edit skill source');
    await afterPendingUpdates(() => expect(labelledControl(dialog, 'Access')?.textContent).toContain('GitHub App'));
    expect(selector(dialog, 'Connection').value).toBe('team_app');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('The saved connection is not in the inventory.'));
    fill(dialog, 'Name', 'Renamed skills');
    click(dialog, 'Save configuration');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('Configuration saved'));
    expect(replace).toHaveBeenCalledExactlyOnceWith(source.id, {
      name: 'Renamed skills', type: 'github', expected_configuration_version: 1,
      config: { ...source.config, access: { type: 'github_app', connection_id: 'team_app' } }
    });

    chooseAccess(dialog, 'Public');
    expect(labelledControl(dialog, 'Connection')).toBeUndefined();
    click(dialog, 'Save configuration');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('Configuration saved'));
    expect(replace).toHaveBeenLastCalledWith(source.id, {
      name: 'Renamed skills', type: 'github', expected_configuration_version: 2, config: source.config
    });
    await expect(api.get(source.id)).resolves.toMatchObject({ configuration_version: 3, config: source.config });
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('manages connections in the App editor without retaining keys or saving the source draft', async (): Promise<void> => {
  const source = storedSkillSource();
  const sources = new InMemorySkillSources([{ ...source, config: { ...source.config, access: { type: 'github_app', connection_id: storedGitHubAppConnection.id } } }]);
  const replace = vi.spyOn(sources, 'replace');
  const api = new InMemoryGitHubAppConnections([storedGitHubAppConnection]);
  const list = vi.spyOn(api, 'list');
  const rotate = vi.spyOn(api, 'rotateKey');
  const connections = new GitHubAppConnectionsState(api);
  const state = new SkillSourcesState(sources, interpretSkillSourceError, new InMemorySkillSourceSync(), interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mountScreen(target, state, connections);
  try {
    await state.refreshList();
    flushSync();
    expect(list).not.toHaveBeenCalled();
    click(target, 'Edit Team skills');
    const dialog = openDialog(target, 'Edit skill source');
    await afterPendingUpdates(() => expect(selector(dialog, 'Connection').textContent).toContain(storedGitHubAppConnection.name));
    fill(dialog, 'Name', 'Uncommitted name');
    click(dialog, 'Manage GitHub App connections');
    click(dialog, 'New connection');
    expect(field(dialog, 'Repository URL').value).toBe(source.config.repository_url);
    expect(target.querySelectorAll('dialog[open]')).toHaveLength(1);
    click(dialog, 'Back');
    click(dialog, 'Rotate key for Team GitHub App');
    expect(labelledControl(dialog, 'Private key (PEM)')).toHaveProperty('value', '');
    fill(dialog, 'Private key (PEM)', 'discarded key');
    flushSync(() => dialog.dispatchEvent(new Event('cancel', { cancelable: true })));
    expect(dialog.open).toBe(true);
    expect(rotate).not.toHaveBeenCalled();
    click(dialog, 'Rotate key for Team GitHub App');
    expect(labelledControl(dialog, 'Private key (PEM)')).toHaveProperty('value', '');

    fill(dialog, 'Private key (PEM)', 'replacement key');
    click(dialog, 'Replace private key');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('GitHub App private key replaced.'));
    expect(rotate).toHaveBeenCalledExactlyOnceWith(storedGitHubAppConnection.id, { private_key: 'replacement key' }, expect.any(AbortSignal));
    expect(labelledControl(dialog, 'Private key (PEM)')).toBeUndefined();
    expect(field(dialog, 'Name').value).toBe('Uncommitted name');
    expect(selector(dialog, 'Connection').value).toBe(storedGitHubAppConnection.id);
    expect(replace).not.toHaveBeenCalled();
    await afterPendingUpdates(() => expect(document.activeElement).toBe(findButton(dialog, 'Manage GitHub App connections')));
  } finally {
    connections.dispose();
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('previews standalone sync for a GitHub App source without offering publication of an unchanged snapshot', async (): Promise<void> => {
  const source = storedSkillSource();
  const api = new InMemorySkillSources([{ ...source, config: { ...source.config, access: { type: 'github_app', connection_id: 'team_app' } } }]);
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
  const screen = mountScreen(target, state);
  try {
    await state.refreshList();
    flushSync();
    click(target, 'Preview sync for Team skills');
    const dialog = openDialog(target, 'Review snapshot');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('No changes since the published snapshot.'));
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
  const screen = mountScreen(target, state);
  try {
    await state.refreshList();
    flushSync();
    const opener = findButton(target, 'Preview sync for Team skills');
    expect(opener?.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
    click(target, 'Preview sync for Team skills');
    let dialog = openDialog(target, 'Review snapshot');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('0 skills found'));
    expect(dialog.querySelector('form')).toBeNull();
    expect(dialog.textContent).toContain('from a previous configuration revision');
    expect(dialog.textContent).toContain(previewCandidate.commit_id);
    expect(dialog.querySelector('time')?.dateTime).toBe('2026-07-14T12:34:56.000Z');
    expect(dialog.textContent).toContain('Removed (1)');
    expect(dialog.textContent).toContain('obsolete-skill');
    expect(dialog.textContent).toContain('will remove all previously published skills');
    expect(findButton(dialog, 'Publish snapshot')).toBeUndefined();
    click(dialog, 'Close');
    await afterPendingUpdates(() => expect(document.activeElement).toBe(opener));
    expect(publish).not.toHaveBeenCalled();

    click(target, 'Preview sync for Team skills');
    dialog = openDialog(target, 'Review snapshot');
    await afterPendingUpdates(() => expect(findButton(dialog, 'Publish and remove all skills')).toBeDefined());
    click(dialog, 'Publish and remove all skills');
    await afterPendingUpdates(() => expect(target.textContent).toContain('Published snapshot for Team skills.'));
    expect(target.querySelector('dialog')).toBeNull();
    expect(publish).toHaveBeenCalledExactlyOnceWith(source.id, previewCandidate.candidate_id);
    await afterPendingUpdates(() => expect(document.activeElement).toBe(opener));
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});
