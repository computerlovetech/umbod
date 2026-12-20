<script lang="ts">
  import { duration } from '#lib/dashboard/activity/presentation.js';
  import type { Measure } from '#lib/dashboard/activity/domain/activity-schemas.js';

  let { measure }: { measure: Measure } = $props();
</script>

{#if measure.value === null}
  <span role="img" aria-label="Not observed" title="Not observed">—</span>
{:else}
  {measure.unit === 'ms' ? duration(measure.value) : measure.value.toLocaleString('en')}
{/if}
{#if measure.samples && measure.samples.eligible > 0}
  <small>{measure.coverage} · {measure.samples.known} of {measure.samples.eligible} observed</small>
{:else if measure.coverage !== 'complete'}
  <small>{measure.coverage}</small>
{/if}

<style>
  small { display: block; font-size: 12px; color: var(--admin-muted); font-weight: 400; }
</style>
