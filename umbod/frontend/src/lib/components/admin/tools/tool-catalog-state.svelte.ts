import type { ToolOutputSchemaState, ToolParameter } from '#lib/components/domains/tools/presentation.js';

export type CatalogTool = {
  readonly name: string;
  readonly title: string;
  readonly description: string;
  readonly activation_status: 'enabled' | 'disabled' | undefined;
  readonly searchTerms?: readonly string[];
} & (
  | { readonly input_schema: Record<string, unknown>; readonly output_schema: Record<string, unknown> | null }
  | { readonly parameters: ToolParameter[]; readonly outputSchema: ToolOutputSchemaState }
);

type ToolView<T extends CatalogTool> = Readonly<T> & CatalogTool;

export const statusOptions = [
  { value: 'all', label: 'All statuses' },
  { value: 'enabled', label: 'Enabled' },
  { value: 'disabled', label: 'Disabled' }
];
const pageSizes = [20, 50, 100];
export const pageSizeOptions = pageSizes.map((size) => ({ value: String(size), label: String(size) }));

export class ToolCatalogState<T extends CatalogTool> {
  #search = $state('');
  #statusFilter = $state('all');
  #pageSize = $state(pageSizes[0]);
  #page = $state(1);
  readonly tools: readonly ToolView<T>[] = $derived.by(() => this.source());
  readonly filteredTools: readonly ToolView<T>[] = $derived.by(() => {
    const query = this.#search.trim().toLowerCase();
    return this.tools.filter((tool) => {
      if (this.#statusFilter !== 'all' && tool.activation_status !== this.#statusFilter) return false;
      return !query || [tool.name, tool.title, tool.description, ...(tool.searchTerms ?? [])]
        .some((value) => value.toLowerCase().includes(query));
    });
  });
  readonly totalCount = $derived(this.tools.length);
  readonly filteredCount = $derived(this.filteredTools.length);
  readonly pageCount = $derived(Math.max(1, Math.ceil(this.filteredCount / this.#pageSize)));
  readonly page = $derived(Math.min(this.#page, this.pageCount));
  readonly paginatedTools: readonly ToolView<T>[] = $derived(this.filteredTools.slice((this.page - 1) * this.#pageSize, this.page * this.#pageSize));
  readonly canGoPrevious = $derived(this.page > 1);
  readonly canGoNext = $derived(this.page < this.pageCount);

  constructor(private readonly source: () => readonly T[]) {}

  get search(): string { return this.#search; }
  get statusFilter(): string { return this.#statusFilter; }
  get pageSize(): number { return this.#pageSize; }
  get countText(): string {
    if (this.pageCount === 1) return `Showing ${this.filteredCount} of ${this.totalCount} tools`;
    const first = (this.page - 1) * this.#pageSize + 1;
    const last = first + this.paginatedTools.length - 1;
    const range = first === last ? String(first) : `${first}–${last}`;
    return `Showing tools ${range} of ${this.filteredCount} matches`;
  }

  reset = (): void => {
    this.#search = '';
    this.#statusFilter = 'all';
    this.#pageSize = pageSizes[0];
    this.#page = 1;
  };

  setSearch = (value: string): void => { this.#search = value; this.#page = 1; };
  setStatusFilter = (value: string): void => {
    if (!statusOptions.some((option) => option.value === value)) return;
    this.#statusFilter = value;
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
}
