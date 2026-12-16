<script lang="ts" generics="T extends CatalogTool">
  import type { ComponentProps, Snippet } from 'svelte';
  import { normalizeNullableToolOutputSchema } from '#lib/admin/tool-output-schema.js';
  import { mapJsonSchemaToToolParameters } from '#lib/components/domains/tools/json-schema-tool-parameters.js';
  import ToolCard from './ToolCard.svelte';
  import CapabilityCatalogGrid from '#lib/components/patterns/catalogues/CapabilityCatalogGrid.svelte';
  import CatalogControls from '#lib/components/patterns/catalogues/CatalogControls.svelte';
  import CatalogPagination from '#lib/components/patterns/catalogues/CatalogPagination.svelte';
  import ScrollableToolCatalog from '#lib/components/patterns/catalogues/ScrollableToolCatalog.svelte';
  import { pageSizeOptions, statusOptions, type CatalogTool, type ToolCatalogState } from './tool-catalog-state.svelte';

  let { listing, emptyMessage, controls: renderControls, details: renderDetails }: {
    listing: ToolCatalogState<T>;
    emptyMessage: string;
    controls: Snippet<[T]>;
    details?: Snippet<[T]>;
  } = $props();
  function schemaProps(tool: CatalogTool): Pick<ComponentProps<typeof ToolCard>, 'parameters' | 'inputSchema' | 'outputSchema'> {
    if ('parameters' in tool) return { parameters: tool.parameters, outputSchema: tool.outputSchema };
    return {
      parameters: mapJsonSchemaToToolParameters(tool.input_schema),
      inputSchema: tool.input_schema,
      outputSchema: normalizeNullableToolOutputSchema(tool.output_schema)
    };
  }
</script>

<CatalogControls ariaLabel="Tool catalog controls" searchLabel="Search tools" searchPlaceholder="Search by tool name, title, or description"
  searchValue={listing.search} onSearchChange={listing.setSearch}
  {statusOptions} statusValue={listing.statusFilter} onStatusChange={listing.setStatusFilter}
  {pageSizeOptions} pageSizeValue={String(listing.pageSize)} onPageSizeChange={listing.setPageSize}
  pageSizeLabel="Tools per page" countText={listing.countText} />
{#if !listing.filteredCount}
  <p class="empty">{listing.totalCount ? 'No tools match your search or filters.' : emptyMessage}</p>
{:else}
  <ScrollableToolCatalog>
    <CapabilityCatalogGrid>
      {#each listing.paginatedTools as tool (tool.name)}
        <li>
          <ToolCard title={tool.title} name={tool.name} description={tool.description} {...schemaProps(tool)}>
            {#snippet controls()}{@render renderControls(tool)}{/snippet}
            {#snippet details()}{@render renderDetails?.(tool)}{/snippet}
          </ToolCard>
        </li>
      {/each}
    </CapabilityCatalogGrid>
  </ScrollableToolCatalog>
  <CatalogPagination ariaLabel="Tool catalog pagination" page={listing.page} pageCount={listing.pageCount}
    canGoPrevious={listing.canGoPrevious} canGoNext={listing.canGoNext} onPrevious={listing.previousPage} onNext={listing.nextPage} />
{/if}

<style>
  .empty { background: var(--admin-soft); border: 1px solid var(--admin-border); border-radius: var(--admin-radius); color: var(--admin-muted); font-size: 14px; line-height: 1.55; margin: 0; padding: 1rem; }
</style>
