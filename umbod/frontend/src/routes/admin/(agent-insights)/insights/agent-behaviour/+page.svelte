<script lang="ts">
  import { resolve } from '$app/paths';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import AgentBehaviourView from '#lib/components/admin/agent-behaviour/AgentBehaviourView.svelte';
  import { getInsightsState } from '#lib/components/admin/insights/insights-context.js';

  const state = getInsightsState();
</script>

<svelte:head><title>Agent behaviour · Insights</title></svelte:head>
<AgentBehaviourView state={state.behaviour} reportId={page.url.searchParams.get('report')} onDeleted={(): Promise<void> => goto(resolve('/admin/(agent-insights)/insights/agent-behaviour'), { replaceState: true })} />
