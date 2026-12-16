<script lang="ts">
  import { flushSync, onMount, type Snippet } from 'svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import HttpSetupStatus from '#lib/components/domains/connectors/portable/HttpSetupStatus.svelte';
  import type { HttpSetupStatus as SetupStatus } from '#lib/components/domains/connectors/portable/http-setup-presentation.js';

  type Lifecycle = {
    readonly status: SetupStatus | undefined;
    open: () => void;
    close: () => void;
    checkStatus: () => void;
  };

  let { state, children }: { state: Lifecycle; children: Snippet } = $props();
  const id = $props.id();

  onMount(() => {
    state.open();
    return state.close;
  });

  function clearOnHide(): void {
    flushSync(state.close);
  }

  function resume(event: PageTransitionEvent): void {
    if (event.persisted) state.open();
  }
</script>

<svelte:window onpagehide={clearOnHide} onpageshow={resume} />

<section class="setup admin-page" aria-labelledby={`${id}-heading`}>
  <header>
    <div class="brand"><img src="/umbod-logo.svg" alt="" width="24" height="24" />Umbod</div>
    <h1 class="admin-title" id={`${id}-heading`}>Finish connector setup</h1>
  </header>
  {#if state.status}
    <HttpSetupStatus status={state.status}>
      {#snippet actions()}
        {#if state.status?.kind === 'retry'}
          <Button variant="secondary" onclick={state.checkStatus}>Check status</Button>
        {/if}
      {/snippet}
    </HttpSetupStatus>
  {:else}
    {@render children()}
  {/if}
</section>

<style>
  .setup { display: grid; gap: 1rem; width: min(100%, 42rem); margin: 0 auto; padding: clamp(1rem, 5vh, 2rem) 1rem; }
  .brand { display: flex; gap: .4rem; align-items: center; margin-bottom: .5rem; color: var(--admin-muted); font-size: .875rem; font-weight: 650; }
</style>
