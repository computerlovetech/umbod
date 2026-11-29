<script lang="ts">
  import AgentTokensWorkspace from '#lib/components/admin/agent-tokens/AgentTokensWorkspace.svelte';
  import type { PageData } from './$types';

  let { data }: { data: PageData } = $props();
</script>

<svelte:head><title>Agent tokens · Administration</title></svelte:head>
{#key data}
  <AgentTokensWorkspace agents={data.agents} groups={data.groups} />
{/key}
