<script lang="ts">
  import WorkspaceNavigationIcon from '#lib/components/shared/workspace/WorkspaceNavigationIcon.svelte';

  let { provider }: { provider: string } = $props();
</script>

<span aria-hidden="true">
  {#if provider === 'filesystem'}
    <WorkspaceNavigationIcon name="files" />
  {:else if provider === 'administrator'}
    <WorkspaceNavigationIcon name="administration" />
  {:else if provider === 'agent-behaviour' || provider === 'portable-authoring'}
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
      <path d={provider === 'agent-behaviour' ? 'M3 12h4l3-7 4 14 3-7h4' : 'm8 6-6 6 6 6m8-12 6 6-6 6m-2-14-4 16'} />
    </svg>
  {:else}
    <WorkspaceNavigationIcon name="settings" />
  {/if}
</span>

<style>
  span { display: inline-grid; place-items: center; flex: none; width: 20px; height: 20px; color: var(--admin-accent); }
</style>
