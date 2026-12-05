<script lang="ts">
  import type { Snippet } from 'svelte';
  import { onDestroy, untrack } from 'svelte';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import { filesystemEnabled } from '#lib/admin/infrastructure/public-configuration.js';
  import { afterNavigate, goto } from '$app/navigation';
  import { page } from '$app/state';
  import GroupPermissionsPage from '#lib/components/admin/group-permissions/GroupPermissionsPage.svelte';
  import GroupPermissionsWorkspace from '#lib/components/admin/group-permissions/GroupPermissionsWorkspace.svelte';
  import { BrowserGroupPermissionsLoader } from '#lib/components/admin/group-permissions/group-permissions-loader.js';
  import { BrowserGroupPermissionsSaver } from '#lib/components/admin/group-permissions/group-permissions-saver.js';
  import { GroupPermissionsRouteState } from '#lib/components/admin/group-permissions/group-permissions-route-state.svelte.js';
  import { GroupPermissionsWorkspaceState } from '#lib/components/admin/group-permissions/group-permissions-workspace-state.svelte.js';
  import { setGroupPermissionsWorkspace } from '#lib/components/admin/group-permissions/group-permissions-context.js';
  import type { LayoutData } from './$types';

  let { data, children }: { data: LayoutData; children: Snippet } = $props();
  const route = new GroupPermissionsRouteState(() => new URL(page.url.href), () => filesystemEnabled(data));
  function updateGroupLink(id: string): void {
    const url = new URL(page.url.href);
    url.searchParams.set('group', id);
    void goto(url, { replace: true, reset: false, state: page.state });
  }

  const state = new GroupPermissionsWorkspaceState(() => data.permissionGroups, new BrowserGroupPermissionsLoader(), new BrowserGroupPermissionsSaver(), () => route.initialTarget, adminApi().namespaces, untrack(() => route.requestedGroupId), updateGroupLink);
  setGroupPermissionsWorkspace(state);
  $effect.pre(() => {
    const identity = data.accountIdentity ?? { kind: 'hidden' as const };
    untrack(() => state.namespaces.observeAccountIdentity(identity));
  });
  afterNavigate(({ shallow }) => {
    if (!shallow) state.activate(route.activeTab, route.requestedGroupId);
  });
  onDestroy(state.dispose);
</script>

<GroupPermissionsPage activeTab={route.activeTab} selectedGroupId={state.selectedGroupId} target={route.initialTarget} filesystemEnabled={filesystemEnabled(data)} description={route.description} backHref={route.backHref}>
  <GroupPermissionsWorkspace {state}>
    {@render children()}
  </GroupPermissionsWorkspace>
</GroupPermissionsPage>
