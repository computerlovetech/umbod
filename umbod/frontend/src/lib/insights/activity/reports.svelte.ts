import type { ActivityApi, Query, Report } from './domain/activity-api.js';
import type { Dimension } from './domain/activity-schemas.js';
import { Panel, readPage } from './panel.svelte.js';
import type { Selection } from './selection.svelte.js';

type Projection = 'summary' | 'conversations' | 'operations' | 'conversation' | 'operation';

export class Reports {
  private snapshot?: string;
  private establishing?: Promise<void>;
  private readonly params: Query<'operations'>;
  readonly groups: readonly { dimension: Dimension; panel: Panel<Report<'summary'>> }[];
  readonly operations: Panel<Report<'operations'>>;
  readonly conversations: Panel<Report<'conversations'>>;
  readonly conversation: Panel<Report<'conversation'>>;
  readonly timeline: Panel<Report<'operations'>>;
  readonly operation: Panel<Report<'operation'>>;
  private conversationId = $state('');
  private history = $state.raw<readonly string[]>([]);

  constructor(
    private readonly api: ActivityApi,
    private readonly signal: AbortSignal,
    private readonly current: () => boolean,
    private readonly failure: (error: unknown) => void,
    selection: Selection
  ) {
    this.params = selection.params;
    const search = selection.search;
    this.groups = selection.dimensions.map((dimension) => ({
      dimension, panel: this.summaryPanel(dimension)
    }));
    this.operations = this.operationList(false);
    this.timeline = this.operationList(true);
    this.conversations = new Panel<Report<'conversations'>>((previous) =>
      readPage(previous, (cursor) => this.project((snapshot) =>
        api.conversations({ ...this.params, ...(search && { q: search }), snapshot, cursor }, signal))), current, failure);
    this.conversation = new Panel(() => this.project((snapshot) =>
      api.conversation({ ...this.params, id: this.conversationId, snapshot }, signal)), current, failure);
    this.operation = new Panel(() => this.project((snapshot) =>
      api.operation({ id: this.history[this.history.length - 1], snapshot }, signal)), current, failure);
  }

  private async project<T extends Report<Projection>>(read: (snapshot?: string) => Promise<T>): Promise<T> {
    while (!this.snapshot && this.establishing) await this.establishing;
    this.signal.throwIfAborted();
    if (this.snapshot) return await read(this.snapshot);
    const first = read();
    this.establishing = first.then((result): void => { this.snapshot = result.snapshot; }, (): void => {}).finally((): void => {
      this.establishing = undefined;
    });
    return await first;
  }

  private summaryPanel(dimension: Dimension): Panel<Report<'summary'>> {
    const daily = dimension === 'day';
    return new Panel<Report<'summary'>>((previous) => readPage(previous, (cursor) =>
      this.project((snapshot) => this.api.summary({
        ...this.params, group_by: dimension, ...(daily && { limit: 100 }), cursor, snapshot
      }, this.signal)), daily), this.current, this.failure);
  }

  private operationList(timeline: boolean): Panel<Report<'operations'>> {
    return new Panel<Report<'operations'>>((previous) => readPage(previous, (cursor) =>
      this.project((snapshot) => this.api.operations({
        ...this.params, ...(timeline && { conversation_id: this.conversationId, order: 'asc' as const }), cursor, snapshot
      }, this.signal))), this.current, this.failure);
  }

  async load(selection: Selection): Promise<void> {
    await Promise.all([
      ...this.groups.map(({ panel }) => panel.retry()),
      selection.showOperations && this.operations.retry(),
      selection.view === 'Conversations' && this.conversations.retry()
    ]);
  }

  get summary(): Report<'summary'> | undefined {
    return this.groups.find(({ panel }): boolean => !!panel.data)?.panel.data;
  }
  get conversationOpen(): boolean { return !!this.conversationId; }
  get operationOpen(): boolean { return this.history.length > 0; }

  openConversation = (id: string): void => {
    this.closeConversation();
    this.conversationId = id;
    void this.conversation.retry();
    void this.timeline.retry();
  };

  closeConversation = (): void => {
    this.conversationId = '';
    this.conversation.reset();
    this.timeline.reset();
  };

  openOperation = (id: string): void => {
    this.history = [...this.history, id];
    this.operation.reset();
    void this.operation.retry();
  };

  back = (): void => {
    this.history = this.history.slice(0, -1);
    this.operation.reset();
    if (this.history.length) void this.operation.retry();
  };
}
