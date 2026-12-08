<script lang="ts">
  import { resolveWorkspaceHref } from '#lib/workspace/navigation.js';
  import WorkspaceNavigationIcon from '#lib/components/shared/workspace/WorkspaceNavigationIcon.svelte';
  import { workspaceTokensHref } from '#lib/workspace/navigation.js';

  let { compact }: { compact: boolean } = $props();
</script>

<div class={['local-mode-control', compact && 'compact']}>
  <span>Local mode</span>
  <a href={resolveWorkspaceHref(workspaceTokensHref)} aria-label="Access tokens" title="Access tokens">
    <WorkspaceNavigationIcon name="key" />
  </a>
</div>

<style>
  .local-mode-control {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: .5rem;
    color: var(--admin-muted);
    font-size: .8125rem;
    font-weight: 600;
    white-space: nowrap;
  }

  .local-mode-control.compact {
    flex-direction: column;
    gap: .125rem;
    font-size: .625rem;
  }

  a {
    display: grid;
    place-items: center;
    width: 32px;
    height: 32px;
    color: var(--admin-muted);
    border-radius: var(--admin-radius);
  }

  a:hover {
    color: var(--admin-accent);
    background: var(--admin-hover);
  }
</style>
