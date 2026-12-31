<script lang="ts">
  import { type ConnectorPermissionTarget } from '#lib/admin/group-permissions.js';
  import ConnectorCapabilities from '#lib/components/admin/connectors/ConnectorCapabilities.svelte';
  import Checkbox from '#lib/components/shared/Checkbox.svelte';
  import type { ConnectorEditor } from './connector-editor.svelte';
  import { CapabilityPicker } from './connector-capability-picker.svelte';
  import CapabilityInventory from './CapabilityInventory.svelte';

  let { state, connector }: { state: ConnectorEditor; connector: ConnectorPermissionTarget } = $props();
  const id = $props.id();
  const picker = new CapabilityPicker(() => state, () => connector);
</script>

<fieldset disabled={state.saving || state.conflict} aria-labelledby={id}>
  <div class="heading">
    <h4 {id}>{picker.managed ? 'Direct capabilities' : 'Capabilities'} <span>{picker.ratio(picker.all)}</span></h4>
      <Checkbox inline id={`${id}-all`} label={`All ${picker.all.length} capabilities`}
        {...picker.selection(picker.all)} disabled={state.saving}
        onchange={(event: Event) => picker.set(picker.all, (event.currentTarget as HTMLInputElement).checked)} />
  </div>
  <ConnectorCapabilities selected="tools" counts={{
    tools: picker.ratio(picker.groups.tools),
    resources: picker.ratio(picker.groups.resources),
    prompts: picker.ratio(picker.groups.prompts)
  }}>
    {#snippet children(tab)}
      <CapabilityInventory {picker} {tab} />
    {/snippet}
  </ConnectorCapabilities>
</fieldset>

<style>
  fieldset {
    border: 0;
    border-top: 1px solid var(--admin-border);
    font-size: 0.875rem;
    font-variant-numeric: tabular-nums;
    margin: 0;
    min-width: 0;
    padding: 1rem 0 0;
  }
  .heading {
    align-items: center;
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    justify-content: space-between;
    margin-bottom: 0.75rem;
  }
  h4 { font-size: 1rem; margin: 0; }
  h4 span { color: var(--admin-muted); font-size: 0.8125rem; }
</style>
