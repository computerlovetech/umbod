<script lang="ts">
  import type { ConnectorCapability as CapabilityTab } from '#lib/admin/connector-capabilities.js';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import Checkbox from '#lib/components/shared/Checkbox.svelte';
  import '#lib/styles/form-fields.css';
  import { CapabilitySearch, type CapabilityPicker } from './connector-capability-picker.svelte';

  let { picker, tab }: { picker: CapabilityPicker; tab: CapabilityTab } = $props();
  const id = $props.id();
  const search = new CapabilitySearch();
  const matches = $derived(picker.groups[tab].filter(search.matches));
  const scope = $derived(search.term ? 'matches' : tab);
  const selectionLabel = $derived(matches.length === 1 ? `Select 1 ${search.term ? 'match' : tab.slice(0, -1)}` : `Select all ${matches.length} ${scope}`);
  const disabled = $derived(picker.saving || !matches.length);
</script>

<input class="form-control" type="search" aria-label={`Search ${tab}`} placeholder={`Search ${tab}…`}
  disabled={picker.saving} value={search.query} oninput={(event) => search.search(event.currentTarget.value)} />
<div class="inventory">
  <div class="actions">
    <Checkbox inline {id} label={selectionLabel} {disabled}
      {...picker.selection(matches)} onchange={(event: Event) => picker.set(matches, (event.currentTarget as HTMLInputElement).checked)} />
    <Button size="compact" variant="quiet" {disabled} onclick={() => picker.set(matches, false)}>Clear {scope}</Button>
  </div>
  <div class="choices">
    {#each matches as capability, index (`${capability.kind}:${capability.key}`)}
      <div class="choice">
        <Checkbox inline id={`${id}-item-${index}`} label={capability.label} aria-label={`${capability.label} ${picker.managed ? 'direct ' : ''}permission`}
          aria-describedby={capability.description ? `${id}-description-${index}` : undefined}
          disabled={picker.saving} checked={picker.granted(capability)}
          onchange={(event: Event) => picker.set([capability], (event.currentTarget as HTMLInputElement).checked)}>
          {#snippet labelContent()}
            {#if capability.label && capability.label !== capability.key}
              <strong>{capability.label}</strong>
            {/if}
            <code>{capability.key}</code>
            {#if capability.description}
              <span id={`${id}-description-${index}`} title={capability.description}>{capability.description}</span>
            {/if}
            {#if picker.managed}
              {@const inherited = picker.sources(capability)}
              {@const direct = picker.granted(capability)}
              <small>
                {#if direct || inherited.length}<b>Effective</b>{:else}No access{/if}
                {#if direct} · Direct{/if}
                {#if inherited.length} · Inherited from {inherited.join(', ')}{/if}
              </small>
            {/if}
          {/snippet}
        </Checkbox>
      </div>
    {:else}
      <p>{search.term ? 'No matches' : `No ${tab} available`}</p>
    {/each}
  </div>
</div>

<style>
  .inventory {
    border: 1px solid var(--admin-border);
    border-radius: var(--admin-radius);
    font-size: 0.8125rem;
    margin-top: 0.75rem;
  }
  .actions {
    align-items: center;
    background: var(--admin-soft);
    border-radius: inherit;
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    justify-content: space-between;
    padding: 0.5rem 1rem;
  }
  .choices {
    border-top: 1px solid var(--admin-border);
    column-gap: 1rem;
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(220px, 100%), 1fr));
    max-height: 16rem;
    overflow: auto;
    padding: 0.3125rem 0.75rem;
  }
  .choice { border-radius: 5px; padding: 0.5625rem 0.25rem; }
  .choice:hover { background: var(--admin-soft); }
  small { display: block; color: var(--admin-muted); overflow-wrap: anywhere; }
  b { color: var(--admin-accent); }
  strong { display: block; font-weight: 600; }
  code { font-family: var(--admin-mono); }
  strong + code { color: var(--admin-muted); font-size: .75rem; }
  span, p { color: var(--admin-muted); font-size: 0.75rem; }
  span { display: -webkit-box; -webkit-line-clamp: 2; line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
</style>
