<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { GroupPermissionsInitialTarget } from '#lib/admin/group-permissions.js';
  import type { GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
  import SubpageContainer from '#lib/components/shared/workspace/SubpageContainer.svelte';
  import GroupPermissionsTabs from './GroupPermissionsTabs.svelte';

  let { activeTab, selectedGroupId = null, target = null, filesystemEnabled = true, description, backHref = null, actions, children }: {
    activeTab: GroupPermissionsTab;
    selectedGroupId?: string | null;
    target?: GroupPermissionsInitialTarget | null;
    filesystemEnabled?: boolean;
    description: string;
    backHref?: string | null;
    actions?: Snippet;
    children: Snippet;
  } = $props();
</script>

<section class="permission-page" aria-labelledby="group-permissions-title">
  {#if backHref !== null}
    <a class="admin-back-link" href={backHref}>← Back to OpenAPI connector</a>
  {/if}
  <SubpageContainer title="Permissions" headingId="group-permissions-title" headingLevel={2} lede={description} {actions}>
    {#snippet navigation()}
      <GroupPermissionsTabs {activeTab} {selectedGroupId} {target} {filesystemEnabled} />
    {/snippet}
    {@render children()}
  </SubpageContainer>
</section>

<style>
  .permission-page :global(.permission-block > h3) { color: var(--admin-muted); font-family: var(--admin-mono); font-size: 12px; font-weight: 500; letter-spacing: 0.5px; margin: 0 0 4px; text-transform: uppercase; }
  .permission-page :global(.permission-block > p) { color: var(--admin-muted); font-size: 13px; line-height: 1.55; margin: 0 0 12px; }
  .permission-page :global(.permission-save) { display: flex; flex-wrap: wrap; gap: 10px; justify-content: flex-end; margin-top: 24px; }
  .permission-page :global(.permission-notice) { margin: 0 0 20px; }
</style>
