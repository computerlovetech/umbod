<script lang="ts">
  import type { Snippet } from 'svelte';
  import { agentBehaviourFindingsHref, workspacePresentation } from '#lib/workspace/navigation.js';
  import SubpageNavigation from '#lib/components/shared/workspace/SubpageNavigation.svelte';

  let { activeId, actions, children }: {
    activeId: 'activity' | 'behaviour';
    actions?: Snippet;
    children: Snippet;
  } = $props();
  const links = [
    { id: 'activity', label: 'Activity', href: workspacePresentation.homeHref },
    { id: 'behaviour', label: 'Agent behaviour', href: agentBehaviourFindingsHref }
  ] as const;
</script>

<div class="admin-page dashboard-frame">
  <header>
    <h1 class="admin-title" tabindex="-1">Dashboard</h1>
    <SubpageNavigation {links} {activeId} label="Dashboard views" />
    {@render actions?.()}
  </header>
  {@render children()}
</div>

<style>
  .dashboard-frame { min-width: 0; overflow-wrap: anywhere; }
  header {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px 20px;
    margin-bottom: 12px;
  }
  header :global(.subpage-navigation) {
    margin: 0 auto 0 0;
    border: 0;
    gap: 4px;
  }
  header :global(.subpage-navigation-item) {
    margin: 0;
    border: 0;
    border-radius: 8px;
    padding: 8px 12px;
    line-height: 1.25;
  }
  header :global(.subpage-navigation-item:hover) { background: var(--admin-soft); }
  header :global(.subpage-navigation-item[aria-current]) {
    background: var(--admin-accent-soft);
    color: var(--admin-accent);
  }
</style>
