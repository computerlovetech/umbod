<script lang="ts">
  import { goto } from '$app/navigation';
  import { onDestroy, onMount } from 'svelte';
  import { agentBehaviourApi } from '#lib/agent-behaviour/infrastructure/api.js';
  import { AgentBehaviourPageState } from '#lib/agent-behaviour/state/page-state.svelte.js';
  import { createPersonalReportsState } from '#lib/agent-behaviour/state/personal-reports-state.svelte.js';
  import AgentBehaviourView from '#lib/components/admin/agent-behaviour/AgentBehaviourView.svelte';
  import PersonalAgentBehaviourView from '#lib/components/personal/agent-behaviour/PersonalAgentBehaviourView.svelte';
  import { agentBehaviourFindingsHref, resolveWorkspaceHref } from '#lib/workspace/navigation.js';
  import { useWorkspace } from '#lib/workspace/workspace-context.js';
  import '#lib/styles/agent-behaviour.css';

  let { reportId }: { reportId: string | null } = $props();
  const workspace = useWorkspace();
  const state = workspace.access.adminAccess === 'allowed'
    ? new AgentBehaviourPageState(agentBehaviourApi())
    : createPersonalReportsState();

  if (state instanceof AgentBehaviourPageState) onMount(state.start);
  onDestroy(workspace.registerDisposal(state.dispose));
  onDestroy(state.dispose);

  function returnToList(): Promise<void> {
    return goto(resolveWorkspaceHref(agentBehaviourFindingsHref), { replaceState: true });
  }
</script>

{#if workspace.verifiedPersonalIdentityKey}
  {#if state instanceof AgentBehaviourPageState}
    <AgentBehaviourView {state} {reportId} onDeleted={returnToList} />
  {:else}
    <PersonalAgentBehaviourView {state} {reportId} />
  {/if}
{/if}
