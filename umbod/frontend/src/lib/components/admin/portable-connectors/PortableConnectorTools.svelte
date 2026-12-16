<script lang="ts">
  import ToolCatalog from '#lib/components/admin/tools/ToolCatalog.svelte';
  import InvocationPolicyControl from '#lib/components/admin/tools/InvocationPolicyControl.svelte';
  import ToolSaveBar from '#lib/components/patterns/catalogues/ToolSaveBar.svelte';
  import AdminSaveAction from '../shared/AdminSaveAction.svelte';
  import AdminToggle from '../shared/AdminToggle.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import type { PortableRuntimeState } from './portable-runtime-state.svelte.js';
  import type { PortableToolsState } from './portable-tools-state.svelte.js';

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
  {:else if state.inventory.status === 'available'}
    <ToolCatalog listing={state.listing} emptyMessage="No tools are reported for this connector.">
      {#snippet controls(tool: (typeof state.listing.tools)[number])}{@render activation(tool.name)}{/snippet}
      {#snippet details(tool: (typeof state.listing.tools)[number])}{@render invocation(tool.name)}{/snippet}
    </ToolCatalog>
  {/if}
</section>

<style>
  h3 { font-size: 1rem; margin: 0 0 .875rem; }
  p, small { color: var(--admin-muted); }
  .invocation { margin-top: 0.75rem; width: fit-content; max-width: 100%; }
  code { font-family: var(--admin-mono); overflow-wrap: anywhere; }
</style>
