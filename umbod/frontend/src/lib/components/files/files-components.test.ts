import { Window } from 'happy-dom';
import { renderWorkspace } from '#lib/components/workspace/render-workspace.test-support.js';
import { render } from 'svelte/server';
import { describe, expect, test, vi } from 'vitest';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { FilesApi } from '#lib/files/api.js';
import type { NodeSummary } from '#lib/files/domain/schemas.js';
import { deferred, fileId, filesystemFixture, filesystemNode, folderId, rootId } from '#lib/files/fixtures.test-support.js';
import { InMemoryFilesApi } from '#lib/files/infrastructure/in-memory-api.test-support.js';
import { FilesState, filesHref } from '#lib/files/state/files-state.svelte.js';
import { UploadState } from '#lib/files/state/upload-state.svelte.js';
import { NewFolderState } from '#lib/files/state/new-folder-state.svelte.js';
import { workspaceNavigation } from '#lib/workspace/navigation.js';
import FilesContent from './FilesContent.svelte';
import FilesPage from './FilesPage.svelte';
import NewFolderForm from './NewFolderForm.svelte';

const navigation = vi.hoisted(() => ({ callback: undefined as ((event: { to: { url: URL } | null }) => void) | undefined }));
vi.mock('$app/navigation', () => ({
  refreshAll: vi.fn(),
  goto: vi.fn(),
  afterNavigate: (callback: (event: { to: { url: URL } | null }) => void): void => { navigation.callback = callback; }
}));

function fixture(): { api: FilesApi; state: FilesState; folder: NewFolderState; upload: UploadState } {
  const api: FilesApi = new InMemoryFilesApi(rootId, filesystemFixture);
  const state = new FilesState(api);
  return { api, state, folder: new NewFolderState(api, state), upload: new UploadState(api, state) };
}

function content(state: FilesState, folder: NewFolderState, upload: UploadState): string {
  return render(FilesContent, { props: { state, folder, upload, signIn: vi.fn() } }).body;
}

describe('Files user composition', () => {
  test('a single namespace root retains its location link and no empty description', async (): Promise<void> => {
    const { state, folder, upload } = fixture();
    try {
      await state.load(null);
      const document = new Window().document;
      document.body.innerHTML = content(state, folder, upload);
      expect(document.querySelector('h1')?.textContent).toBe('Files');
      const actions = document.querySelector('[aria-label="Location actions"]');
      expect(actions?.querySelector('button[aria-label="Actions for “My files”"]')).not.toBeNull();
      for (const label of ['Upload file', 'New folder']) {
        const button = actions?.querySelector(`button[aria-label="${label}"]`);
        expect(button).not.toBeNull();
        expect(button?.hasAttribute('title')).toBe(false);
        expect(button?.nextElementSibling?.getAttribute('role')).toBe('tooltip');
        expect(button?.nextElementSibling?.textContent).toBe(label);
        expect(button?.textContent?.trim()).toBe('');
        expect(button?.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
      }
      expect(actions?.closest('header')).not.toBeNull();
      expect(document.querySelector('header h1')?.textContent).toBe('Files');
      expect(document.querySelector('header .permission-badge')).toBeNull();
      const workspace = document.querySelector('[aria-label="Files workspace"]');
      expect(workspace).not.toBeNull();
      expect(workspace!.contains(document.querySelector('h1')!)).toBe(false);
      expect(workspace!.contains(actions!)).toBe(false);
      expect(workspace?.querySelector('nav[aria-label="File locations"]')).not.toBeNull();
      expect(document.querySelector('nav[aria-label="File locations"] a[aria-current="page"]')?.getAttribute('href')).toBe(filesHref(rootId));
      expect(document.querySelector('header nav[aria-label="File path"] [aria-current="page"]')?.textContent).toBe('My files');
      expect(document.querySelector('[aria-label="Description"]')).toBeNull();
      expect(document.querySelector('nav[aria-label="File locations"]')?.textContent).toContain('My files');
      expect(document.body.textContent).not.toContain('No description.');
    } finally {
      upload.dispose();
      folder.dispose();
      state.dispose();
    }
  });

  test('multiple namespaces retain switching links and show the selected namespace in breadcrumbs', async (): Promise<void> => {
    const { api, state, folder, upload } = fixture();
    const namespaces = await api.filesystem.listNamespaces();
    vi.spyOn(api.filesystem, 'listNamespaces').mockResolvedValue([
      ...namespaces,
      { ...namespaces[0], id: folderId, root_node_id: folderId, kind: 'shared', name: 'Team files' }
    ]);
    try {
      for (const [id, name] of [[rootId, 'My files'], [folderId, 'Team files']]) {
        await state.load(id);
        const document = new Window().document;
        document.body.innerHTML = content(state, folder, upload);
        const navigation = document.querySelector('nav[aria-label="File locations"]');
        expect(navigation).not.toBeNull();
        expect(navigation?.querySelectorAll('a')).toHaveLength(3);
        expect(navigation?.querySelector('[aria-current="page"]')?.textContent?.trim()).toBe(name);
        expect(navigation?.querySelector(`a[href="${filesHref(id)}"]`)).not.toBeNull();
        expect(document.querySelector('h1')?.textContent).toBe('Files');
        expect(document.querySelector('header nav[aria-label="File path"] [aria-current="page"]')?.textContent).toBe(name);
      }
    } finally {
      upload.dispose();
      folder.dispose();
      state.dispose();
    }
  });

  test('personal home is the Files page itself, including the upload destination', async (): Promise<void> => {
    const home = filesystemNode({ id: folderId, parent_id: rootId, name: 'Home-internal-identity' });
    const api = new InMemoryFilesApi(rootId, [filesystemFixture[0], home, filesystemFixture[2]]);
    vi.spyOn(api.filesystem, 'getHome').mockImplementation((signal) => api.filesystem.getNode(folderId, signal));
    const state = new FilesState(api);
    const folder = new NewFolderState(api, state);
    const upload = new UploadState(api, state);
    await state.load(null);
    upload.show();
    const body = content(state, folder, upload);
    expect(body).toContain('Files</h1>');
    expect(body).toContain('Notes.txt');
    expect(body).not.toContain(home.name);
    expect(body).toContain('aria-label="File path"');
    expect(body).toContain('Actions for “My files”');
    expect(body).toContain('Upload file');
    expect(body).toContain('New folder');
    upload.dispose();
    folder.dispose();
    state.dispose();
  });

  test.each(['Home-internal-identity', 'Renamed storage'])('root presents the resolved home independently of its stored name %s', async (name): Promise<void> => {
    const home = filesystemNode({ id: folderId, parent_id: rootId, name });
    const other = filesystemNode({ id: fileId, parent_id: rootId, name: 'Home-not-my-folder' });
    const api = new InMemoryFilesApi(rootId, [filesystemFixture[0], home, other]);
    vi.spyOn(api.filesystem, 'getHome').mockImplementation((signal) => api.filesystem.getNode(folderId, signal));
    const state = new FilesState(api);
    const folder = new NewFolderState(api, state);
    const upload = new UploadState(api, state);
    try {
      await state.load(rootId);
      const document = new Window().document;
      document.body.innerHTML = content(state, folder, upload);
      const link = document.querySelector(`tbody a[href="${filesHref(folderId)}"]`);
      expect(link).not.toBeNull();
      expect(link?.textContent?.trim()).toBe('My files');
      expect(link?.getAttribute('title')).toBe('My files');
      expect(link?.querySelector('svg')?.getAttribute('aria-label')).toBe('Home folder');
      expect(link?.closest('tr')?.classList.contains('home-row')).toBe(true);
      expect(link?.closest('tr')?.querySelector('button')?.getAttribute('aria-label')).toBe('Actions for “My files”');
      expect(document.body.innerHTML).not.toContain(name);
      const ordinary = document.querySelector(`tbody a[href="${filesHref(fileId)}"]`);
      expect(ordinary?.textContent?.trim()).toBe(other.name);
      expect(ordinary?.querySelector('svg')?.getAttribute('aria-label')).toBe('Folder');
      expect(ordinary?.closest('tr')?.classList.contains('home-row')).toBe(false);
      expect(state.children.find((node) => node.id === folderId)?.name).toBe(name);
      expect((await api.filesystem.getNode(folderId)).name).toBe(name);
    } finally {
      upload.dispose();
      folder.dispose();
      state.dispose();
    }
  });

  test('Files navigation exists for both regular and administrator workspaces', (): void => {
    for (const allowed of [false, true]) {
      expect(workspaceNavigation(allowed)).toContainEqual({ id: 'files', label: 'Files', href: '/files', icon: 'files' });
    }
    expect(workspaceNavigation(false).some((item) => item.href.startsWith('/admin'))).toBe(false);
  });

  test('shell renders unprivileged and loads every URL selection including history navigation independently', async (): Promise<void> => {
    const { api } = fixture();
    const getRoot = vi.spyOn(api.filesystem, 'browse');
    const getNode = vi.spyOn(api.filesystem, 'getNode');
    const getChildren = vi.spyOn(api.filesystem, 'listChildren');
    const currentUser = vi.fn(() => deferred<never>().promise);
    const body = renderWorkspace(FilesPage, { props: { createApi: () => api, createWorkspaceApi: () => ({ profile: { get: currentUser } }) } }, '/files').body;
    expect(body).toContain('aria-label="Workspace navigation"');
    expect(body).toContain('href="/files"');
    expect(body).not.toContain('href="/admin"');
    expect(body).toContain('Loading files');
    expect(getRoot).not.toHaveBeenCalled();
    navigation.callback?.({ to: { url: new URL('https://umbod.test/files') } });
    await vi.waitFor(() => expect(getChildren).toHaveBeenCalledWith(rootId, expect.any(AbortSignal)));
    navigation.callback?.({ to: { url: new URL('https://umbod.test' + filesHref(folderId)) } });
    await vi.waitFor(() => expect(getChildren).toHaveBeenCalledWith(folderId, expect.any(AbortSignal)));
    navigation.callback?.({ to: { url: new URL('https://umbod.test/files') } });
    await vi.waitFor(() => expect(getRoot).toHaveBeenCalledTimes(3));
    await vi.waitFor(() => expect(getChildren).toHaveBeenCalledTimes(3));
    navigation.callback?.({ to: { url: new URL('https://umbod.test' + filesHref(fileId)) } });
    await vi.waitFor(() => expect(getNode).toHaveBeenCalledWith(fileId, expect.any(AbortSignal)));
    expect(getChildren).toHaveBeenCalledTimes(3);
    expect(currentUser).not.toHaveBeenCalled();
  });

  test('root is labelled Files with accessible compact items and authorized upload', async (): Promise<void> => {
    const { state, folder, upload } = fixture();
    await state.load(null);
    await vi.waitFor(() => expect(upload.available).toBe(true));
    const body = content(state, folder, upload);
    expect(body).toContain('Files</h1>');
    expect(body).toContain('aria-label="File path"');
    expect(body).toContain('New folder');
    expect(body).toContain('Projects');
    expect(body).toContain('aria-label="Folder"');
    expect(body).toContain('Updated');
    expect(body).toContain('href="' + filesHref(folderId) + '"');
    expect(body).toContain('Upload file');
    expect(body).not.toMatch(/Download|\bShare\b|Search|Next page|Create file|New file/);
  });

  test.each([null, folderId])('item rows retain one native navigation link and a separate actions menu in %s', async (selection: string | null): Promise<void> => {
    const { state, folder, upload } = fixture();
    await state.load(selection);
    for (const item of state.children) {
      await vi.waitFor(() => expect(state.rowEditing.controllers.get(item.id)?.update.canRename).toBe(true));
    }
    const document = new Window().document;
    document.body.innerHTML = content(state, folder, upload);
    const rows = Array.from(document.querySelectorAll('tbody .item-row'));
    expect(rows).toHaveLength(state.children.length);
    for (const [index, row] of rows.entries()) {
      const item = state.children[index];
      const links = row.querySelectorAll('a');
      expect(links).toHaveLength(1);
      expect(links[0].getAttribute('href')).toBe(filesHref(item.id));
      expect(links[0].classList.contains('item-name')).toBe(true);
      expect(row.hasAttribute('tabindex')).toBe(false);
      expect(row.getAttribute('role')).toBe('row');
      expect(row.hasAttribute('aria-selected')).toBe(false);
      const actions = row.querySelector('button[aria-haspopup="menu"]');
      expect(actions?.getAttribute('aria-label')).toBe(`Actions for “${item.name}”`);
      expect(actions?.closest('a')).toBeNull();
      expect(row.querySelectorAll('button')).toHaveLength(1);
    }
  });

  test('deep file details share the authoritative navigation and parent link without duplicate headings', async (): Promise<void> => {
    const { state, folder, upload } = fixture();
    await state.load(fileId);
    const body = content(state, folder, upload);
    expect(body).toContain('aria-label="File details"');
    expect(body).toContain('Notes.txt');
    expect(body).toContain('text/plain');
    expect(body).toContain('Planning');
    expect(body).toContain('aria-label="Parent folder"');
    expect(body).not.toContain(' Up ');
    expect(body).toContain('Projects');
    expect(body).toContain('Files</h1>');
    expect(body).not.toContain('<h2>Notes.txt');
    expect(body).not.toContain('Open parent folder');
    expect(body).not.toContain('New folder');
    expect(body).not.toMatch(/Upload|Download|\bShare\b|Search/);
  });

  test('a stalled browse exposes no partial heading, path or mutations', async (): Promise<void> => {
    const { api, state, folder, upload } = fixture();
    const listing = deferred<NodeSummary[]>();
    vi.spyOn(api.filesystem, 'listChildren').mockReturnValueOnce(listing.promise);
    const loading = state.load(folderId);
    await Promise.resolve();
    const document = new Window().document;
    document.body.innerHTML = content(state, folder, upload);
    expect(document.querySelector('#files-heading')?.textContent).toBe('Files');
    expect(document.querySelector('.mobile-path a')).toBeNull();
    expect(document.querySelector('nav[aria-label="File path"]')).toBeNull();
    expect(document.body.textContent).toContain('Loading files');
    expect(state.phase).toBe('loading');
    expect(state.creationTarget()).toBeUndefined();
    expect(document.querySelector('#upload-file-button, #new-folder-button, .row-delete')).toBeNull();
    listing.resolve([filesystemFixture[2]]);
    await loading;
    expect(state.phase).toBe('ready');
  });

  test.each([
    [new Error('private listing diagnostic'), "Couldn't load files"],
    [new HttpError(403, 'private listing diagnostic', {}), "You don't have access"]
  ])('a failed browse hides heading, path and actions', async (error, message): Promise<void> => {
    const { api, state, folder, upload } = fixture();
    vi.spyOn(api.filesystem, 'listChildren').mockRejectedValueOnce(error);
    await state.load(folderId);
    await Promise.resolve();
    const document = new Window().document;
    document.body.innerHTML = content(state, folder, upload);
    expect(document.querySelector('#files-heading')?.textContent).toBe('Files');
    expect(document.querySelector('.mobile-path a')).toBeNull();
    expect(document.querySelector('nav[aria-label="File path"]')).toBeNull();
    expect(document.body.textContent).toContain(message);
    expect(document.body.textContent).not.toContain('private listing diagnostic');
    expect(document.body.textContent).not.toContain('This folder is empty');
    expect(state.phase).not.toBe('ready');
    expect(state.creationTarget()).toBeUndefined();
    expect(document.querySelector('#upload-file-button, #new-folder-button, .row-delete')).toBeNull();
  });

  test('renders empty, loading, denied and failed states distinctly', async (): Promise<void> => {
    const { api, state, folder, upload } = fixture();
    expect(content(state, folder, upload)).toContain('Loading files');
    vi.spyOn(api.filesystem, 'listChildren').mockResolvedValueOnce([]);
    await state.load(null);
    expect(content(state, folder, upload)).toContain('This folder is empty.');
    vi.spyOn(api.filesystem, 'browse').mockRejectedValueOnce(new HttpError(403, 'Forbidden', {}));
    await state.load(null);
    expect(content(state, folder, upload)).toContain("You don't have access");
    expect(content(state, folder, upload)).not.toContain('This folder is empty.');
    expect(content(state, folder, upload)).not.toContain('New folder');
    vi.spyOn(api.filesystem, 'browse').mockRejectedValueOnce(new Error('private diagnostic'));
    await state.reload();
    expect(content(state, folder, upload)).toContain("Couldn't load files");
    expect(content(state, folder, upload)).not.toContain('private diagnostic');
  });

  test('actual upload authentication rejection preserves sign-in recovery without a probe retry', async (): Promise<void> => {
    const { api, state, folder, upload } = fixture();
    await state.load(null);
    upload.show();
    upload.select([new File(['content'], 'Retained.txt', { type: 'text/plain' })]);
    vi.spyOn(api.filesystem, 'uploadFile').mockRejectedValueOnce(new AuthenticationRequiredError());
    await upload.submit();
    const body = content(state, folder, upload);
    expect(state.uploadAvailability).toBe('sign-in');
    expect(body).toContain('Sign in to check upload availability.');
    const document = new Window().document;
    document.body.innerHTML = body;
    expect(document.querySelector('.availability-error button')?.textContent).toBe('Sign in');
    expect(document.querySelector('#upload-file-button')).toBeNull();
    expect(body).not.toContain('Retry upload check');
    expect(body).not.toContain("Couldn't check upload availability");
  });

  test('folder form preserves denied input, disables all submits while pending and exposes uncertainty reload', async (): Promise<void> => {
    const { api, state, folder } = fixture();
    await state.load(null);
    folder.show();
    folder.changeName('Keep me');
    vi.spyOn(api.filesystem, 'createFolder').mockRejectedValueOnce(new HttpError(403, 'Forbidden', {}));
    await folder.submit();
    const rejected = render(NewFolderForm, { props: { state: folder } }).body;
    expect(rejected).toContain('aria-label="New folder"');
    expect(rejected).toContain('for="folder-name"');
    expect(rejected).toContain('value="Keep me"');
    expect(rejected).toContain('role="alert"');
    const pending = deferred<never>();
    vi.spyOn(api.filesystem, 'createFolder').mockImplementationOnce(() => pending.promise);
    const write = folder.submit();
    const document = new Window().document;
    document.body.innerHTML = render(NewFolderForm, { props: { state: folder } }).body;
    expect(document.querySelector('input')?.disabled).toBe(true);
    expect(document.querySelector('button[type="submit"]')?.hasAttribute('disabled')).toBe(true);
    pending.reject(new Error('lost reply'));
    await write;
    expect(render(NewFolderForm, { props: { state: folder } }).body).toContain('Reload folder');
  });
});
