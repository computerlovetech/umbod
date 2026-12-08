import type { CatalogueCapability } from '../domain/schemas';

export type CapabilityGroup = 'tools' | 'prompts' | 'resources';

export const capabilityGroups: CapabilityGroup[] = ['tools', 'prompts', 'resources'];
export const toolPageSizes = [20, 50, 100] as const;
type ToolPageSize = (typeof toolPageSizes)[number];

export const capabilityGroupLabels: Record<CapabilityGroup, string> = {
  tools: 'Tools',
  prompts: 'Prompts',
  resources: 'Resources'
};

function capabilityGroup(capability: CatalogueCapability): CapabilityGroup {
  if (capability.kind === 'tool') return 'tools';
  if (capability.kind === 'prompt') return 'prompts';
  return 'resources';
}

export class CapabilitiesState {
  #activeGroup = $state<CapabilityGroup>('tools');
  #search = $state('');
  #pageSize = $state<ToolPageSize>(toolPageSizes[0]);
  #requestedPage = $state(1);
  #filteredCapabilities = $derived.by((): readonly CatalogueCapability[] => {
    const query = this.#search.trim().toLocaleLowerCase();
    return this.readCapabilities().filter((capability) =>
      capabilityGroup(capability) === this.#activeGroup &&
      (!query || `${capability.name} ${capability.description}`.toLocaleLowerCase().includes(query))
    );
  });

  constructor(private readonly readCapabilities: () => readonly CatalogueCapability[]) {}

  get counts(): Record<CapabilityGroup, number> {
    const counts = { tools: 0, prompts: 0, resources: 0 };
    for (const capability of this.readCapabilities()) counts[capabilityGroup(capability)]++;
    return counts;
  }

  get activeGroup(): CapabilityGroup { return this.#activeGroup; }
  get search(): string { return this.#search; }
  get pageSize(): ToolPageSize { return this.#pageSize; }
  get pageCount(): number { return Math.max(1, Math.ceil(this.#filteredCapabilities.length / this.#pageSize)); }
  get page(): number { return Math.min(this.#requestedPage, this.pageCount); }
  get canGoPrevious(): boolean { return this.page > 1; }
  get canGoNext(): boolean { return this.page < this.pageCount; }
  get toolCountText(): string { return `Showing ${this.#filteredCapabilities.length} of ${this.counts.tools} tools`; }

  get visibleCapabilities(): readonly CatalogueCapability[] {
    if (this.#activeGroup !== 'tools') return this.#filteredCapabilities;
    const start = (this.page - 1) * this.#pageSize;
    return this.#filteredCapabilities.slice(start, start + this.#pageSize);
  }

  selectGroup = (group: CapabilityGroup): void => {
    this.#activeGroup = group;
    this.setSearch('');
  };

  setSearch = (search: string): void => {
    this.#search = search;
    this.#requestedPage = 1;
  };

  setPageSize = (value: string): void => {
    const size = toolPageSizes.find((option) => String(option) === value);
    if (size === undefined) return;
    this.#pageSize = size;
    this.#requestedPage = 1;
  };

  previousPage = (): void => { this.#requestedPage = Math.max(1, this.page - 1); };
  nextPage = (): void => { this.#requestedPage = Math.min(this.pageCount, this.page + 1); };
}
