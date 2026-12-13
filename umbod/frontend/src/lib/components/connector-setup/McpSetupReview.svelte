<script lang="ts">
  import { onMount } from 'svelte';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import { setupMessages } from '../admin/downstream-mcp-connectors/mcp-handoff.js';
  import type { McpSetupReviewState } from './mcp-setup-review-state.svelte.js';

  let { state }: { state: McpSetupReviewState } = $props();

  onMount(() => {
    void state.load();
    return state.dispose;
  });
</script>

<section class="setup admin-page">
  <h1 class="admin-title">Finish MCP connector setup</h1>
  {#if state.failed}
    <p role="alert">Could not verify this setup request. Check the link and your administrator access.</p>
    <Button variant="secondary" onclick={state.load}>Check status</Button>
  {:else if state.review?.status === 'needs_attention'}
    <p role="status">{setupMessages[state.review.reason]}</p>
  {:else}
    <p role="status">Checking setup…</p>
  {/if}
</section>

<style>
  .setup { display: grid; gap: 1rem; width: min(100%, 42rem); margin: 0 auto; padding: clamp(1rem, 5vh, 2rem) 1rem; }
</style>
