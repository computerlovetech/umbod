<script lang="ts">
  import AgentDiagnostics from '#lib/components/admin/agent-behaviour/AgentDiagnostics.svelte';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
</script>

<svelte:head><title>Agent diagnostics</title></svelte:head>
{#if data.accountIdentity.kind === 'visible'}
  {#key data.accountIdentity.hiddenValues.id}
    <AgentDiagnostics />
  {/key}
{:else}
  <p class="admin-message admin-message--error" role="alert">Administration access is no longer available. Reload or sign in again.</p>
{/if}
