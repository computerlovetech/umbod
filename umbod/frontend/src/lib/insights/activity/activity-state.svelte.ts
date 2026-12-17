import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import { projectUsage } from '#lib/dashboard/chart-projections.js';
import type { ActivityApi, Report } from './domain/activity-api.js';
import type { Harness } from './domain/activity-schemas.js';
import { Panel } from './panel.svelte.js';
import { Reports } from './reports.svelte.js';
import { Selection } from './selection.svelte.js';

type Access = 'allowed' | 'sign-in' | 'forbidden';

export class ActivityState {
  private controller = new AbortController();
  private disposed = false;
  private restarting = false;
  private authorization = $state<Access>('allowed');
  private notice = $state('');
  private results = $state.raw<Reports>();
  private readonly current = (): boolean => !this.disposed && this.identity === this.currentIdentity();
  readonly selection = new Selection((): void => { void this.load(); });

  constructor(
    private readonly api: ActivityApi,
    private readonly identity: string,
    private readonly currentIdentity: () => string
  ) {}

  private fail = (error: unknown): void => {
    if (error instanceof AuthenticationRequiredError || (error instanceof HttpError && [401, 403].includes(error.status))) {
      this.authorization = error instanceof HttpError && error.status === 403 ? 'forbidden' : 'sign-in';
      this.suspend();
    } else if (error instanceof HttpError && error.status === 410 && !this.restarting) {
      void this.load('Snapshot expired. Refreshed from the first page.');
    }
  };

  readonly discovery = new Panel<Report<'harnesses'>>(
    () => this.api.harnesses({}, this.controller.signal), this.current, this.fail);
  readonly collection = new Panel<Report<'collection'>>(
    () => this.api.collection(this.selection.window, this.controller.signal), this.current, this.fail);
  readonly mcp = new Panel<Report<'mcp'>>(
    () => this.api.mcp(this.selection.window, this.controller.signal), this.current, this.fail);

  get access(): Access { return this.authorization; }
  get message(): string { return this.notice; }
  get reports(): Reports | undefined { return this.results; }
  get charts(): ReturnType<typeof projectUsage> { return projectUsage(this.mcp.data?.summary); }
  get selected(): Harness | undefined {
    return this.discovery.data?.items.find((item): boolean => item.id === this.selection.harness);
  }
  get missing(): boolean {
    return !!this.discovery.data && !!this.selection.harness &&
      (!this.selected || (!!this.selection.selectedVariant && !this.selected.variants.includes(this.selection.selectedVariant)));
  }

  refresh = (): Promise<void> => {
    this.selection.updateRange();
    this.discovery.reset();
    return this.load();
  };

  private async load(notice = ''): Promise<void> {
    if (!this.current()) return;
    this.controller.abort();
    this.controller = new AbortController();
    this.authorization = 'allowed';
    this.notice = notice;
    this.restarting = !!notice;
    this.results = undefined;
    this.mcp.reset();
    this.collection.reset();
    if (!this.discovery.data) this.discovery.reset();
    if (this.selection.view === 'MCP requests') return await this.mcp.retry();
    if (this.selection.view === 'Collection health') return await this.collection.retry();
    const { signal } = this.controller;
    const current = (): boolean => !signal.aborted && this.current();
    this.results = new Reports(this.api, signal, current, this.fail, this.selection);
    await Promise.all([!this.discovery.data && this.discovery.retry(), this.results.load(this.selection)]);
    if (current()) this.restarting = false;
  }

  suspend = (): void => {
    this.controller.abort();
    this.results = undefined;
    this.notice = '';
    this.discovery.reset();
    this.mcp.reset();
    this.collection.reset();
  };

  dispose = (): void => {
    this.disposed = true;
    this.suspend();
  };
}
