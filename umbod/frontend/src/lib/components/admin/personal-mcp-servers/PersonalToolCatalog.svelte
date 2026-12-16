<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import type { PersonalToolAdministration } from '#lib/admin/personal-mcp-servers/tool-administration.js';
  import ToolCatalog from '#lib/components/admin/tools/ToolCatalog.svelte';
  import AdminSaveAction from '../shared/AdminSaveAction.svelte';
  import ToolSaveBar from '#lib/components/patterns/catalogues/ToolSaveBar.svelte';
  import DownstreamMcpToolActivationToggle from '../downstream-mcp-connectors/DownstreamMcpToolActivationToggle.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import { PersonalToolState } from './personal-tool-state.svelte';

  let { connectorId, api, accessLost, locked }: {
    connectorId: string;
    api: PersonalToolAdministration;
    accessLost: () => void;
    locked: boolean;
  } = $props();

  const catalog = untrack(() => new PersonalToolState(api, connectorId, accessLost));
  onMount(() => {
    void catalog.load();
    return catalog.dispose;
  });
</script>

{#snippet activation(name: string, revision: (typeof catalog.tools)[number]['revisions'][number])}
  <DownstreamMcpToolActivationToggle tool={revision.toggle} disabled={locked || !catalog.canEdit(name)}
    onActivationChange={(_: string, status: 'enabled' | 'disabled') => catalog.toggle(name, revision.fingerprint, status)} />
{/snippet}

<section aria-label="Personal tools">
  <header>
    <h3>Tools</h3>
    {#if !catalog.pending && (!catalog.dirty || catalog.failure)}
      <Button variant="secondary" disabled={locked} onclick={catalog.load}>Reload tools</Button>
    {/if}
  </header>
  {#if catalog.failure}
    <p role="alert">{catalog.failure}</p>
  {:else if !catalog.loaded}
    <DelayedSpinner active label="Loading personal tools" />
  {:else if !catalog.tools.length}
    <p>A user with connector access must connect their account and discover tools first. New tools start disabled.</p>
  {:else}
    <ToolSaveBar message={catalog.message} dirty={catalog.dirty} pending={catalog.pending}>
      <form onsubmit={(event) => { event.preventDefault(); void catalog.save(); }}>
        <AdminSaveAction label="Save tools" loadingLabel="Saving tools..." loading={catalog.pending}
          disabled={locked || catalog.pending || !catalog.dirty} message={catalog.message}
          tone={catalog.pending ? 'saving' : catalog.dirty ? 'warning' : 'success'} icon={catalog.dirty ? '!' : '✓'} />
      </form>
    </ToolSaveBar>
    <ToolCatalog listing={catalog.listing} emptyMessage="No tools have been discovered.">
      {#snippet controls(tool: (typeof catalog.tools)[number])}
        {#if tool.revisions.length === 1}
          {@const revision = tool.revisions[0]}
          {@render activation(tool.name, revision)}
        {/if}
      {/snippet}
      {#snippet details(tool: (typeof catalog.tools)[number])}
        {#each tool.revisions as revision (revision.fingerprint)}
          <div class="revision">
            <div class="status">
              <strong>{revision.status}</strong>
              {#if !revision.available}<span>Unavailable</span>{/if}
              {#if revision.change}<span>{revision.change}</span>{/if}
              {#if tool.revisions.length > 1}{@render activation(tool.name, revision)}{/if}
            </div>
            <details>
              <summary>Revision <code>{revision.fingerprint.slice(0, 12)}</code></summary>
              <code>{revision.fingerprint}</code>
              <p>{revision.contract.title}</p>
              <p>{revision.contract.description}</p>
              <pre>{JSON.stringify({
                input_schema: revision.contract.input_schema,
                output_schema: revision.contract.output_schema_status === 'present' ? revision.contract.output_schema : null,
                annotations: revision.contract.annotations,
                execution: revision.contract.execution
              }, null, 2)}</pre>
            </details>
          </div>
        {/each}
      {/snippet}
    </ToolCatalog>
  {/if}
</section>

<style>
  section { margin-top: 1.25rem; font-size: 0.875rem; overflow-wrap: anywhere; }
  header, .status { display: flex; align-items: center; flex-wrap: wrap; gap: 0.5rem; }
  header { justify-content: space-between; margin-bottom: 0.875rem; }
  h3 { margin: 0; font-size: 1rem; }
  p, details { color: var(--admin-muted); }
  [role="alert"] { color: var(--admin-danger-text); }
  .revision { border-top: 1px solid var(--admin-border); padding-top: 0.75rem; margin-top: 0.75rem; }
  .status strong { margin-right: auto; }
  .status span { color: var(--admin-warning-text); font-size: 0.8125rem; }
  summary { cursor: pointer; margin-top: 0.5rem; }
  pre { background: var(--admin-soft); padding: 0.75rem; white-space: pre-wrap; font-size: 0.75rem; }
</style>
