<script lang="ts">
  import { mapJsonSchemaToToolParameters } from '#lib/components/shared/tools/json-schema-tool-parameters.js';
  import ToolCard from '#lib/components/shared/tools/ToolCard.svelte';
  import ToolDescription from '#lib/components/shared/tools/ToolDescription.svelte';
  import ToolParameterDetails from '#lib/components/shared/tools/ToolParameterDetails.svelte';
  import InvocationPolicyControl from '../connectors/InvocationPolicyControl.svelte';
  import ToolSaveBar from '../connectors/ToolSaveBar.svelte';
  import AdminSaveAction from '../shared/AdminSaveAction.svelte';
  import AdminToggle from '../shared/AdminToggle.svelte';
  import Button from '../shared/Button.svelte';
  import CapabilityCatalogGrid from '../shared/CapabilityCatalogGrid.svelte';
  import CatalogControls from '../shared/CatalogControls.svelte';
  import CatalogPagination from '../shared/CatalogPagination.svelte';
  import ScrollableToolCatalog from '../shared/ScrollableToolCatalog.svelte';
  import type { PortableRuntimeState } from './portable-runtime-state.svelte.js';
  import { portableToolPageSizeOptions, portableToolStatusOptions, type PortableToolsState } from './portable-tools-state.svelte.js';

  let { state, runtime }: { state: PortableToolsState; runtime: PortableRuntimeState } = $props();
  const heading = $props.id();
  const settings = $derived(runtime.toolSettings);
  const saveMessage = $derived(runtime.savingTools ? 'Saving tool changes' : settings.dirty ? 'Unsaved tool changes' : 'All tool changes saved');

  function saveTools(event: SubmitEvent): void {
    event.preventDefault();
    void runtime.saveTools();
  }

</script>

{#snippet activation(name: string)}
  {@const checked = settings.activationChecked(name)}
  {#if checked !== undefined}
    <AdminToggle {checked} ariaLabel={`${name} activation`}
      disabled={runtime.controlsDisabled} onchange={() => settings.toggleActivation(name)} />
  {/if}
{/snippet}

{#snippet invocation(name: string)}
  {@const mode = settings.mode(name)}
  {#if mode}
    <div class="invocation">
      <InvocationPolicyControl toolId={name} {mode} disabled={runtime.controlsDisabled}
        conflict={settings.hasPolicyConflict(name)} onchange={settings.setMode} />
    </div>
    {#if mode === 'ask'}
      <small>Ask requires an approval-capable MCP client and cannot run through <code>execute_code</code>.</small>
    {/if}
  {/if}
{/snippet}

<section aria-labelledby={heading}>
  <h3 id={heading}>Tools</h3>
  {#if settings.canEdit && state.count}
    <ToolSaveBar message={saveMessage} dirty={settings.dirty} pending={runtime.savingTools}>
      <form onsubmit={saveTools}>
        <AdminSaveAction label="Save tools" loadingLabel="Saving tools..." loading={runtime.savingTools}
          disabled={!settings.canSave} message={saveMessage}
          tone={runtime.savingTools ? 'saving' : settings.dirty ? 'warning' : 'success'} icon={settings.dirty ? '!' : '✓'} />
      </form>
    </ToolSaveBar>
  {/if}
  {#if state.inventory.status === 'loading'}
    <p role="status">Loading tools…</p>
  {:else if state.inventory.status === 'failed'}
    <p role="alert">Could not load the portable connector tools.</p>
    <Button variant="secondary" onclick={state.load}>Reload tools</Button>
  {:else if state.inventory.status === 'missing'}
    <p role="alert">This portable connector could not be found.</p>
  {:else if state.inventory.status === 'unavailable'}
    <p role="status">Tool inventory is unavailable for this connector.</p>
  {:else if state.inventory.status === 'available' || state.inventory.status === 'keys_only'}
    {#if state.inventory.status === 'keys_only'}<p>Only tool keys are available for this connector.</p>{/if}
    <CatalogControls ariaLabel="Tool catalog controls" searchLabel="Search tools" searchPlaceholder="Search by tool name or description"
      searchValue={state.search} onSearchChange={state.setSearch}
      statusOptions={portableToolStatusOptions} statusValue={state.statusFilter} onStatusChange={state.setStatusFilter}
      pageSizeOptions={portableToolPageSizeOptions} pageSizeValue={state.pageSize} onPageSizeChange={state.setPageSize}
      pageSizeLabel="Tools per page" countText={state.countText} />
    {#if !state.count}
      <p>{state.inventory.status === 'keys_only' ? 'No tool keys are listed for this connector.' : 'No tools are reported for this connector.'}</p>
    {:else if !state.paginatedTools.length}
      <p>No tools match your search or filters.</p>
    {:else}
      <ScrollableToolCatalog>
        <CapabilityCatalogGrid>
          {#each state.paginatedTools as tool (tool.operation_name)}
            <li>
              {#if 'description' in tool}
                <ToolCard title={tool.operation_name} name={tool.operation_name}>
                  {#snippet controls()}{@render activation(tool.operation_name)}{/snippet}
                  {#snippet description()}
                    {@render invocation(tool.operation_name)}
                    <ToolDescription description={tool.description} />
                  {/snippet}
                  {#snippet parameters()}
                    <ToolParameterDetails parameters={mapJsonSchemaToToolParameters(tool.input_schema)} inputSchema={tool.input_schema} />
                  {/snippet}
                </ToolCard>
              {:else}
                <code>{tool.operation_name}</code>{@render activation(tool.operation_name)}{@render invocation(tool.operation_name)}
              {/if}
            </li>
          {/each}
        </CapabilityCatalogGrid>
      </ScrollableToolCatalog>
      <CatalogPagination ariaLabel="Tool catalog pagination" page={state.page} pageCount={state.pageCount}
        canGoPrevious={state.canGoPrevious} canGoNext={state.canGoNext} onPrevious={state.previousPage} onNext={state.nextPage} />
    {/if}
  {/if}
</section>

<style>
  h3 { font-size: 1rem; margin: 0 0 .875rem; }
  p, small { color: var(--admin-muted); }
  .invocation { margin-top: 0.75rem; width: fit-content; max-width: 100%; }
  code { font-family: var(--admin-mono); overflow-wrap: anywhere; }
</style>
