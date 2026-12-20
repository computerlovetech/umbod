<script lang="ts">
  import { beforeNavigate } from '$app/navigation';
  import { onDestroy, onMount, untrack } from 'svelte';
  import { agentBehaviourApi } from '#lib/agent-behaviour/infrastructure/api.js';
  import { ConfigurationState } from '#lib/agent-behaviour/state/configuration-state.svelte.js';
  import type { ConfigurationPort } from '#lib/agent-behaviour/api.js';
  import ConfigurationView from './ConfigurationView.svelte';

  let { api = agentBehaviourApi().configuration }: { api?: ConfigurationPort } = $props();
  const state = new ConfigurationState(untrack(() => api));

  beforeNavigate(({ to, type, willUnload, shallow, cancel }): void => {
    if (shallow || (!state.dirty && !state.editorDirty)) return;
    if (!willUnload && to?.route.id === '/admin/agent-diagnostics' && to.url.searchParams.get('tab') !== 'reporting') return;
    if (type === 'leave' || !window.confirm('Leave and lose your unsaved Agent diagnostics changes?')) cancel();
  });

  onMount((): void => { void state.load(); });
  onDestroy(state.dispose);
</script>

{#if state.allowed}
  <ConfigurationView {state} />
{:else}
  <p class="admin-message admin-message--error" role="alert">Administration access is no longer available. Reload or sign in again.</p>
{/if}
