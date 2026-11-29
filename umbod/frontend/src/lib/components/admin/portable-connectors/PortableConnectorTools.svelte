<script lang="ts">
  import { onMount } from 'svelte';
  import { mapJsonSchemaToToolParameters } from '#lib/components/shared/tools/json-schema-tool-parameters.js';
  import ToolCard from '#lib/components/shared/tools/ToolCard.svelte';
  import ToolDescription from '#lib/components/shared/tools/ToolDescription.svelte';
  import ToolParameterDetails from '#lib/components/shared/tools/ToolParameterDetails.svelte';
  import InvocationPolicyControl from '../connectors/InvocationPolicyControl.svelte';
  import ToolSaveBar from '../connectors/ToolSaveBar.svelte';
  import AdminSaveAction from '../shared/AdminSaveAction.svelte';
  import Button from '../shared/Button.svelte';
  import CapabilityCatalogGrid from '../shared/CapabilityCatalogGrid.svelte';
  import type { PortableRuntimeState } from './portable-runtime-state.svelte.js';
  import ScrollableToolCatalog from '../shared/ScrollableToolCatalog.svelte';
  import type { PortableToolsState } from './portable-tools-state.svelte.js';

  let { state, runtime }: { state: PortableToolsState; runtime: PortableRuntimeState } = $props();
  const heading = $props.id();
  const settings = $derived(runtime.toolSettings);
  const saveMessage = $derived(runtime.savingTools ? 'Saving tool changes' : settings.dirty ? 'Unsaved tool changes' : 'All tool changes saved');

  function saveTools(event: SubmitEvent): void {
    event.preventDefault();
    void runtime.saveTools();
  }

  onMount(() => {
    void state.load();
    return state.dispose;
  });
</script>

{#snippet runtimeControls(name: string)}
  {@const status = runtime.toolStatus(name)}
  {@const action = settings.activationAction(name)}
  {@const mode = settings.mode(name)}
  {#if status}
    <div class="activation">
      <span>{status}</span>
      {#if action}
        {#if settings.hasActivationChange(name)}<span>→ {action === 'Enable' ? 'Disabled' : 'Enabled'} when saved</span>{/if}
        <Button type="button" variant="secondary" size="compact" aria-label={`${action} ${name}`}
          disabled={runtime.controlsDisabled} onclick={() => settings.toggleActivation(name)}>{action}</Button>
      {/if}
    </div>
  {/if}
  {#if mode}
    <InvocationPolicyControl toolId={name} {mode} disabled={runtime.controlsDisabled}
      conflict={settings.hasPolicyConflict(name)} onchange={settings.setMode} />
    {#if mode === 'ask'}
      <small>Ask requires an approval-capable MCP client and cannot run through <code>execute_code</code>.</small>
    {/if}
  {/if}
{/snippet}

<section aria-labelledby={heading}>
  <h3 id={heading}>Tools</h3>
  {#if settings.canEdit && ((state.inventory.status === 'available' && state.inventory.tools.length) || (state.inventory.status === 'keys_only' && state.inventory.tool_keys.length))}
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
  {:else if state.inventory.status === 'keys_only'}
    <p>Only tool keys are available for this connector.</p>
    {#if state.inventory.tool_keys.length}
      <ScrollableToolCatalog>
        <CapabilityCatalogGrid>
          {#each new Set(state.inventory.tool_keys) as key (key)}
            <li><code>{key}</code>{@render runtimeControls(key)}</li>
          {/each}
        </CapabilityCatalogGrid>
      </ScrollableToolCatalog>
    {:else}
      <p>No tool keys are listed for this connector.</p>
    {/if}
  {:else if state.inventory.status === 'available'}
    {#if state.inventory.tools.length}
      <ScrollableToolCatalog>
        <CapabilityCatalogGrid>
          {#each state.inventory.tools as tool (tool.operation_name)}
            <li>
              <ToolCard title={tool.operation_name} name={tool.operation_name}>
                {#snippet controls()}{@render runtimeControls(tool.operation_name)}{/snippet}
                {#snippet description()}<ToolDescription description={tool.description} />{/snippet}
                {#snippet parameters()}
                  <ToolParameterDetails parameters={mapJsonSchemaToToolParameters(tool.input_schema)} inputSchema={tool.input_schema} />
                {/snippet}
              </ToolCard>
            </li>
          {/each}
        </CapabilityCatalogGrid>
      </ScrollableToolCatalog>
    {:else}
      <p>No tools are reported for this connector.</p>
    {/if}
  {/if}
</section>

<style>
  h3 { font-size: 1rem; margin: 0 0 .875rem; }
  p, small { color: var(--admin-muted); }
  .activation { align-items: center; color: var(--admin-muted); display: flex; flex-wrap: wrap; font-size: .8125rem; gap: .5rem; }
  code { font-family: var(--admin-mono); overflow-wrap: anywhere; }
</style>
