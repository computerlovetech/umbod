<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import type { PanelView } from '#lib/dashboard/activity/panel.svelte.js';

  let { panel, more = false }: { panel: PanelView<unknown>; more?: boolean } = $props();
</script>

{#if panel.error}
  <div role="alert">{panel.error} <Button size="compact" variant="secondary" onclick={panel.retry}>Retry</Button></div>
{:else if panel.pending}
  <span role="status">Loading…</span>
{:else if more}
  <Button size="compact" variant="secondary" onclick={panel.retry}>Load more</Button>
{/if}
