<script lang="ts">
  import type { Snippet } from 'svelte';
  import { setupAttentionMessages, type PortableSetupStatus } from './portable-setup-presentation.js';

  let { status, actions }: { status: PortableSetupStatus; actions?: Snippet } = $props();

  const progress = {
    loading: 'Loading connector setup…',
    saving: 'Saving connection…',
    cancelling: 'Cancelling setup…',
    checking: 'Checking the setup outcome…',
    opening: 'Opening connector…'
  };
</script>

{#if status.kind === 'needs_attention'}
  <p role="status">{setupAttentionMessages[status.reason]}</p>
{:else if status.kind === 'unavailable'}
  <p role="status">This setup link is unavailable. Check that you opened the original link in the correct Umbod workspace.</p>
{:else if status.kind === 'retry'}
  <p role="alert">Could not confirm the setup status. Check status before trying again.</p>
{:else}
  <p role="status">{progress[status.kind]}</p>
{/if}

{@render actions?.()}
