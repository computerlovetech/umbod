import type { DirectoryPage, ManagedEntry, SearchDirectory } from './target-pickers.js';

export class DirectorySearch {
  private request: AbortController | null = null;
  private term = $state('');
  private page = $state.raw<DirectoryPage>();
  private status = $state<'loading' | 'ready' | 'failed'>('loading');

  constructor(private readonly directory: SearchDirectory) {}

  get query(): string { return this.term; }
  get entries(): readonly ManagedEntry[] { return this.page?.entries ?? []; }
  get hasMore(): boolean { return this.page?.hasMore ?? false; }
  get loading(): boolean { return this.status === 'loading'; }
  get failed(): boolean { return this.status === 'failed'; }

  search = async (query: string): Promise<void> => {
    this.request?.abort();
    const request = new AbortController();
    this.request = request;
    this.term = query;
    this.page = undefined;
    this.status = 'loading';
    try {
      const page = await this.directory.search(query, request.signal);
      if (request.signal.aborted) return;
      this.page = page;
      this.status = 'ready';
    } catch {
      if (!request.signal.aborted) this.status = 'failed';
    }
  };

  dispose(): void { this.request?.abort(); }
}
