import type { CreateGitHubAppConnection, GitHubAppConnection } from './domain/github-app-connection-schemas.js';
import { repositoryIdentity } from './domain/schemas.js';
import { gitHubAppConnectionError } from './github-app-connection-errors.js';
import type { GitHubAppConnections } from './github-app-connections-port.js';

type ConnectionOption = Readonly<{ value: string; label: string; disabled?: boolean }>;

type View = { readonly kind: 'closed' | 'inventory' | 'create' }
  | { readonly kind: 'rotate'; readonly connection: GitHubAppConnection };

export class GitHubAppConnectionsState {
  #items = $state.raw<readonly GitHubAppConnection[]>([]);
  #listStatus = $state<'loading' | 'failed' | 'ready'>('loading');
  #view = $state.raw<View>({ kind: 'closed' });
  #pending = $state(false);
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
    } catch {
      if (!request.signal.aborted) this.#listStatus = 'failed';
    } finally {
      this.#listRequest = undefined;
    }
  };

  open = (): void => {
    if (this.#disposed || this.#view.kind !== 'closed') return;
    this.#show({ kind: 'inventory' });
    void this.refresh();
  };

  close = (): void => {
    if (!this.#pending) this.#show({ kind: 'closed' });
  };

  back = (): void => {
    if (this.#pending) return;
    this.#show({ kind: 'inventory' });
    void this.refresh();
  };

  startCreate = (): void => {
    if (this.#view.kind === 'inventory') this.#show({ kind: 'create' });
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
    return [...options, ...eligible.map(({ id, name, repository_url }) => ({ value: id, label: `${name} — ${repository_url}` }))];
  }

  connection(id: string): GitHubAppConnection | undefined {
    return this.#items.find((item) => item.id === id);
  }

  create = async (command: CreateGitHubAppConnection): Promise<void> => {
    if (this.#view.kind !== 'create') return;
    await this.#run(async (signal): Promise<void> => {
      const created = await this.api.create(command, signal);
      if (signal.aborted) return;
      this.#items = [...this.#items.filter(({ id }) => id !== created.id), created];
    }, 'GitHub App connection created.');
  };

  rotate = async (privateKey: string): Promise<void> => {
    const view = this.#view;
    if (view.kind !== 'rotate') return;
    await this.#run((signal) => this.api.rotateKey(view.connection.id, { private_key: privateKey }, signal),
      'GitHub App private key replaced.');
  };

  dispose = (): void => {
    this.#disposed = true;
    this.#listRequest?.abort();
    this.#mutation?.abort();
    this.#items = [];
    this.#show({ kind: 'closed' });
  };

  #show(view: View): void {
    this.#view = view;
    this.#error = '';
    this.#notice = '';
  }

  async #run(send: (signal: AbortSignal) => Promise<void>, notice: string): Promise<void> {
    if (this.#disposed || this.#pending) return;
    const request = new AbortController();
    this.#mutation = request;
    this.#pending = true;
    this.#error = '';
    try {
      await send(request.signal);
      if (request.signal.aborted) return;
      this.#show({ kind: 'inventory' });
      this.#notice = notice;
    } catch (error) {
      if (!request.signal.aborted) this.#error = gitHubAppConnectionError(error);
    } finally {
      this.#pending = false;
      this.#mutation = undefined;
    }
  }
}
