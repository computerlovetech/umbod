<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import { views } from '#lib/insights/activity/selection.svelte.js';
  import { icon } from '#lib/insights/activity/presentation.js';
  import type { ActivityState } from '#lib/insights/activity/activity-state.svelte.js';
  import PanelStatus from './PanelStatus.svelte';

  let { state }: { state: ActivityState } = $props();
  const periods = [7, 30] as const;
</script>

{#snippet controls(selection: ActivityState['selection'])}
  <div class="controls">
    <div class="switch" role="group" aria-label="Time period">
      {#each periods as days (days)}
        <Button variant="unstyled" aria-pressed={selection.days === days} onclick={() => selection.selectPeriod(days)}>{days} days</Button>
      {/each}
      <Button variant="unstyled" aria-pressed={selection.days === 'custom'} aria-expanded={selection.editing} onclick={selection.editRange}>Custom</Button>
    </div>
    {#if selection.projection}
      <PanelStatus panel={state.discovery} />
      {#if state.discovery.data}
        <label class="picker">
          <span aria-hidden="true">{icon(state.selected?.icon_key ?? null)}</span>
          <select aria-label="Harness" value={selection.harness} onchange={(event) => selection.selectHarness(event.currentTarget.value)}>
            <option value="">All harnesses</option>
            {#if !state.selected && selection.harness}<option value={selection.harness}>{selection.harness} (missing)</option>{/if}
            {#each state.discovery.data.items as item (item.id)}
              <option value={item.id}>{item.display_name}</option>
            {/each}
          </select>
        </label>
        {#if state.selected?.variants.length}
          <select aria-label="Variant" value={selection.selectedVariant} onchange={(event) => selection.selectVariant(event.currentTarget.value)}>
            <option value="">All variants</option>
            {#each state.selected.variants as variant (variant)}
              <option value={variant}>{variant}</option>
            {/each}
          </select>
        {/if}
      {:else if selection.harness}
        <span>{selection.harness} {selection.selectedVariant}</span>
      {/if}
    {/if}
    <Button variant="secondary" size="compact" onclick={state.refresh}>Refresh activity</Button>
  </div>
  {#if selection.editing}
    <form class="controls" onsubmit={(event) => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      const start = form.get('from');
      const end = form.get('to');
      if (typeof start === 'string' && typeof end === 'string') selection.applyRange(start, end);
    }}>
      <label>From <input required type="date" name="from" value={selection.window.from.slice(0, 10)} /></label>
      <label>Until (exclusive) <input required type="date" name="to" value={selection.window.to.slice(0, 10)} /></label>
      <Button type="submit">Apply</Button>
      {#if selection.rangeError}<span role="alert">Choose a period of 1–90 days.</span>{/if}
    </form>
  {/if}
  <small>{selection.window.from.slice(0, 10)} to {selection.window.to.slice(0, 10)} (exclusive) · UTC</small>
  <nav aria-label="Activity views">
    {#each views as view (view)}
      <Button variant="unstyled" aria-pressed={selection.view === view} onclick={() => selection.navigate(view)}>{view}</Button>
    {/each}
  </nav>
  {#if selection.projection}
    {#if state.missing}<span role="alert">The selected harness or variant is no longer listed. Filters are unchanged.</span>{/if}
    {#if selection.filtered}
      <div class="controls">
        {#each selection.labels as label (label)}<span class="outcome">{label}</span>{/each}
        {#if selection.search}<span>Search: {selection.search}</span>{/if}
        <Button variant="quiet" size="compact" onclick={() => selection.selectHarness('')}>Clear filters</Button>
      </div>
    {/if}
  {/if}
{/snippet}

{@render controls(state.selection)}
