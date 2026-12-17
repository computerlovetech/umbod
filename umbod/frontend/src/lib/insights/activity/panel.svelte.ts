import { HttpError } from '#lib/admin/infrastructure/transport.js';

export interface PanelView<T> {
  readonly data: T | undefined;
  readonly error: string;
  readonly pending: boolean;
  readonly retry: () => Promise<void>;
}

export class Panel<T> implements PanelView<T> {
  private value = $state.raw<T>();
  private message = $state('');
  private loading = $state(false);
  private revision = 0;

  constructor(
    private readonly read: (previous?: T) => Promise<T>,
    private readonly current: () => boolean,
    private readonly failure: (error: unknown) => void
  ) {}

  get data(): T | undefined { return this.value; }
  get error(): string { return this.message; }
  get pending(): boolean { return this.loading; }

  reset = (): void => {
    this.revision++;
    this.loading = false;
    this.message = '';
    this.value = undefined;
  };

  retry = async (): Promise<void> => {
    if (this.loading || !this.current()) return;
    const revision = ++this.revision;
    this.loading = true;
    this.message = '';
    try {
      const result = await this.read(this.value);
      if (revision === this.revision && this.current()) this.value = result;
    } catch (error) {
      if (revision !== this.revision || !this.current()) return;
      this.message = error instanceof HttpError && error.status === 404 ? 'Record no longer available.' : 'Data unavailable.';
      this.failure(error);
    } finally {
      if (revision === this.revision) this.loading = false;
    }
  };
}

export async function readPage<T, P extends { items: T[]; next_cursor: string | null; snapshot: string }>(
  previous: P | undefined, fetchPage: (cursor?: string) => Promise<P>, all = false
): Promise<P> {
  let page = await fetchPage(previous?.next_cursor ?? undefined);
  const items = [...(previous?.items ?? []), ...page.items];
  while (all && page.next_cursor) {
    if (items.length >= 100 || !page.items.length) throw new Error('Invalid daily series');
    page = await fetchPage(page.next_cursor);
    items.push(...page.items);
  }
  return { ...page, items };
}
