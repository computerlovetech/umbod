import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { Capabilities } from '#lib/admin/capability-contract.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';

type CatalogTool = Capabilities<'tools'>['tools'][number];
type ToolsInventory =
  | { status: 'available'; tools: CatalogTool[] }
  | { status: 'loading' | 'missing' | 'failed' | 'unavailable' };
const activationStatuses = ['all', 'enabled', 'disabled'] as const;
const pageSizes = [20, 50, 100] as const;
type ActivationStatus = typeof activationStatuses[number];
type PageSize = typeof pageSizes[number];

export const portableToolStatusOptions = [
  { value: 'all', label: 'All statuses' },
  { value: 'enabled', label: 'Enabled' },
  { value: 'disabled', label: 'Disabled' }
];
export const portableToolPageSizeOptions = pageSizes.map((size) => ({ value: String(size), label: String(size) }));

export class PortableToolsState {
  #inventory = $state.raw<ToolsInventory>({ status: 'loading' });
  #request: AbortController | undefined;
  #search = $state('');
  #statusFilter = $state<ActivationStatus>('all');
  #pageSize = $state<PageSize>(20);
  #page = $state(1);

  constructor(
    private readonly connectorId: string,
    private readonly api: Pick<PortableConnectors, 'capabilities'>,
    private readonly activationEnabled: (name: string) => boolean | undefined
  ) {}

  #tools: CatalogTool[] = $derived(this.#inventory.status === 'available' ? this.#inventory.tools : []);
  #filteredTools = $derived.by(() => {
    const query = this.#search.trim().toLowerCase();
    return this.#tools.filter((tool) => {
      if (this.#statusFilter !== 'all' && this.activationEnabled(tool.name) !== (this.#statusFilter === 'enabled')) return false;
      return !query || tool.name.toLowerCase().includes(query) || tool.description.toLowerCase().includes(query);
    });
  });
  paginatedTools = $derived(this.#filteredTools.slice((this.page - 1) * this.#pageSize, this.page * this.#pageSize));

  get inventory(): ToolsInventory { return this.#inventory; }
  get count(): number | undefined {
    return this.#inventory.status === 'available' ? this.#tools.length : undefined;
  }
  get countText(): string {
    if (this.pageCount === 1) return `Showing ${this.#filteredTools.length} of ${this.#tools.length} tools`;
    const first = (this.page - 1) * this.#pageSize + 1;
    const last = first + this.paginatedTools.length - 1;
    const range = first === last ? `${first}` : `${first}–${last}`;
    return `Showing tools ${range} of ${this.#filteredTools.length} matches`;
  }
  get search(): string { return this.#search; }
  get statusFilter(): ActivationStatus { return this.#statusFilter; }
  get pageSize(): string { return String(this.#pageSize); }
  get pageCount(): number { return Math.max(1, Math.ceil(this.#filteredTools.length / this.#pageSize)); }
  get page(): number { return Math.min(this.#page, this.pageCount); }
  get canGoPrevious(): boolean { return this.page > 1; }
  get canGoNext(): boolean { return this.page < this.pageCount; }

  setSearch = (value: string): void => { this.#search = value; this.#page = 1; };
  setStatusFilter = (value: string): void => {
    const status = activationStatuses.find((status) => status === value);
    if (status === undefined) return;
    this.#statusFilter = status;
    this.#page = 1;
  };
  setPageSize = (value: string): void => {
    const size = pageSizes.find((size) => String(size) === value);
    if (size === undefined) return;
    this.#pageSize = size;
    this.#page = 1;
  };
  previousPage = (): void => { if (this.canGoPrevious) this.#page = this.page - 1; };
  nextPage = (): void => { if (this.canGoNext) this.#page = this.page + 1; };

  load = async (): Promise<void> => {
    if (this.#request) return;
    const request = new AbortController();
    this.#request = request;
    this.#inventory = { status: 'loading' };
    try {
      const { tools_status, tools } = await this.api.capabilities.get('portable', this.connectorId, ['tools'], request.signal);
      if (request.signal.aborted) return;
      this.#inventory = tools_status === 'unavailable' ? { status: 'unavailable' } : { status: 'available', tools };
    } catch (error) {
      if (!request.signal.aborted) {
        this.#inventory = { status: error instanceof HttpError && error.status === 404 ? 'missing' : 'failed' };
      }
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  };

  async refresh(): Promise<boolean> {
    this.dispose();
    await this.load();
    return this.inventory.status === 'available';
  }

  dispose = (): void => {
    this.#request?.abort();
    this.#request = undefined;
  };
}
