<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import type { ActivityState } from '#lib/dashboard/activity/activity-state.svelte.js';

  let { state }: { state: ActivityState } = $props();
  const periods = [7, 30] as const;
</script>

<div class="activity-period">
  <div class="switch" role="group" aria-label="Time period">
    {#each periods as days (days)}
      <Button variant="unstyled" aria-pressed={state.selection.days === days} onclick={() => state.selection.selectPeriod(days)}>{days} days</Button>
    {/each}
    <Button variant="unstyled" aria-pressed={state.selection.days === 'custom'} aria-expanded={state.selection.editing} onclick={state.selection.editRange}>Custom</Button>
  </div>
  <Button variant="secondary" size="compact" onclick={state.refresh}>Refresh activity</Button>
</div>
