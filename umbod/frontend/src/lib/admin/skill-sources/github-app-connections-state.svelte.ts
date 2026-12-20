import { untrack } from 'svelte';
import type { CreateGitHubAppConnection, GitHubAppConnection } from './domain/github-app-connection-schemas.js';
import { repositoryIdentity } from './domain/schemas.js';
import { gitHubAppConnectionError, unconfirmedConnectionChange } from './github-app-connection-errors.js';
import type { GitHubAppConnections } from './github-app-connections-port.js';

type ConnectionOption = Readonly<{ value: string; label: string; disabled?: boolean }>;

type View = { readonly kind: 'closed' | 'inventory' | 'create' }
  | { readonly kind: 'rotate'; readonly connection: GitHubAppConnection };

export class GitHubAppConnectionsState {
  #items = $state.raw<readonly GitHubAppConnection[]>([]);
  #listStatus = $state<'loading' | 'failed' | 'ready'>('loading');
  #view = $state.raw<View>({ kind: 'closed' });
  #pending = $state(false);
  #createNeedsInventory = $state(false);
  #error = $state('');
  #notice = $state('');
  #listRequest: AbortController | undefined;
  #mutation: AbortController | undefined;
  #disposed = false;

  constructor(private readonly api: GitHubAppConnections) {}

  get items(): readonly GitHubAppConnection[] { return this.#items; }
  get listStatus(): 'loading' | 'failed' | 'ready' { return this.#listStatus; }
  get view(): View { return this.#view; }
  get pending(): boolean { return this.#pending; }
  get createNeedsInventory(): boolean { return this.#createNeedsInventory; }
  get reviewingInventory(): boolean { return this.#view.kind === 'create' && this.#error === unconfirmedConnectionChange; }
  get error(): string { return this.#error; }
  get notice(): string { return this.#notice; }

  refresh = async (): Promise<void> => {
    if (this.#disposed || this.#listRequest) return;
    const request = new AbortController();
    const previous = this.#items;
    this.#listRequest = request;
    this.#listStatus = 'loading';
    try {
      const items = await this.api.list(request.signal);
      if (request.signal.aborted) return;
      const created = this.#items.filter((item) => !previous.includes(item) && !items.some(({ id }) => id === item.id));
      this.#items = [...items, ...created];
      this.#listStatus = 'ready';
      this.#createNeedsInventory = false;
    } catch {
      if (!request.signal.aborted) this.#listStatus = 'failed';
    } finally {
      if (this.#listRequest === request) this.#listRequest = undefined;
    }
  };

  observeInventory = (): (() => void) => {
    untrack(() => { void this.refresh(); });
    return this.#cancelInventory;
  };

  #cancelInventory = (): void => {
    this.#listRequest?.abort();
    this.#listRequest = undefined;
  };

  open = (): void => {
    if (this.#disposed || this.#view.kind !== 'closed') return;
    this.#show({ kind: 'inventory' });
  };

  close = (): void => {
    if (this.#pending) return;
    this.#cancelInventory();
    this.#show({ kind: 'closed' });
  };

  back = (): void => {
    if (this.#pending || (this.#view.kind !== 'create' && this.#view.kind !== 'rotate')) return;
    this.#show({ kind: 'inventory' });
    if (this.#createNeedsInventory) void this.refresh();
  };

  finishEditing = (): void => {
    if (!this.#pending) this.#view = { kind: 'closed' };
  };

  startCreate = (): void => {
    if (this.#view.kind === 'inventory' && !this.#createNeedsInventory) this.#show({ kind: 'create' });
  };

  startRotation = (id: string): void => {
    const connection = this.connection(id);
    if (this.#view.kind === 'inventory' && connection) this.#show({ kind: 'rotate', connection });
  };

  options(repositoryUrl: string, selectedId: string): readonly ConnectionOption[] {
    const identity = repositoryIdentity(repositoryUrl);
    const eligible = this.#items.filter((item) => !identity || repositoryIdentity(item.repository_url) === identity);
    const options: ConnectionOption[] = [{ value: '', label: 'Choose a connection', disabled: true }];
    if (selectedId && !eligible.some(({ id }) => id === selectedId)) {
      options.push({ value: selectedId, label: `Saved connection (${selectedId})`, disabled: true });
    }
    return [...options, ...eligible.map(({ id, name, repository_url }) => ({ value: id, label: `${name} (${id}) — ${repository_url}` }))];
  }

  connection(id: string): GitHubAppConnection | undefined {
    return this.#items.find((item) => item.id === id);
  }

  create = (command: CreateGitHubAppConnection): Promise<GitHubAppConnection | undefined> => {
    if (this.#view.kind !== 'create' || this.#createNeedsInventory) return Promise.resolve(undefined);
    return this.#run((signal) => this.api.create(command, signal), 'GitHub App connection created.', (created) => {
      this.#items = [...this.#items.filter(({ id }) => id !== created.id), created];
    });
  };

  rotate = async (privateKey: string): Promise<void> => {
    const view = this.#view;
    if (view.kind !== 'rotate') return;
    await this.#run((signal) => this.api.rotateKey(view.connection.id, { private_key: privateKey }, signal),
      'GitHub App private key replaced.');
  };

  dispose = (): void => {
    this.#disposed = true;
    this.#cancelInventory();
    this.#mutation?.abort();
    this.#items = [];
    this.#show({ kind: 'closed' });
  };

  #show(view: View): void {
    this.#view = view;
    this.#error = '';
    this.#notice = '';
  }

  async #run<T>(send: (signal: AbortSignal) => Promise<T>, notice: string, apply?: (result: T) => void): Promise<T | undefined> {
    if (this.#disposed || this.#pending) return undefined;
    const request = new AbortController();
    this.#mutation = request;
    this.#pending = true;
    this.#error = '';
    try {
      const result = await send(request.signal);
      if (request.signal.aborted) return undefined;
      apply?.(result);
      this.#show({ kind: 'inventory' });
      this.#notice = notice;
      return result;
    } catch (error) {
      if (!request.signal.aborted) {
        this.#error = gitHubAppConnectionError(error);
        if (this.reviewingInventory) {
          this.#cancelInventory();
          this.#createNeedsInventory = true;
        }
      }
      return undefined;
    } finally {
      this.#pending = false;
      this.#mutation = undefined;
    }
  }
}
