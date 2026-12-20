<script lang="ts">
  import type { Snippet } from 'svelte';
  import { onDestroy, untrack } from 'svelte';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import { afterNavigate, beforeNavigate, goto } from '$app/navigation';
  import { page } from '$app/state';
  import GroupPermissionsPage from '#lib/components/admin/group-permissions/GroupPermissionsPage.svelte';
  import GroupPermissionsWorkspace from '#lib/components/admin/group-permissions/GroupPermissionsWorkspace.svelte';
  import { BrowserGroupPermissionsLoader } from '#lib/components/admin/group-permissions/group-permissions-loader.js';
  import { BrowserGroupPermissionsSaver } from '#lib/components/admin/group-permissions/group-permissions-saver.js';
  import { GroupPermissionsRouteState } from '#lib/components/admin/group-permissions/group-permissions-route-state.svelte.js';
  import { GroupPermissionsWorkspaceState } from '#lib/components/admin/group-permissions/group-permissions-workspace-state.svelte.js';
  import { setGroupPermissionsWorkspace } from '#lib/components/admin/group-permissions/group-permissions-context.js';
  import { SkillGrantsState } from '#lib/components/admin/group-permissions/skill-grants-state.svelte.js';
  import type { LayoutData } from './$types';

  let { data, children }: { data: LayoutData; children: Snippet } = $props();
  const route = new GroupPermissionsRouteState(() => new URL(page.url.href));
  function updateGroupLink(id: string): void {
    void goto(route.groupHref(id), { replace: true, reset: false, state: page.state });
  }

  const api = adminApi();
  const state = new GroupPermissionsWorkspaceState(
    () => data.permissionGroups, new BrowserGroupPermissionsLoader(), new BrowserGroupPermissionsSaver(),
    api.namespaces, api.internalProviders, new SkillGrantsState(api.skillGrants, api.skillSources),
    untrack(() => route.requestedGroupId), updateGroupLink
  );
  setGroupPermissionsWorkspace(state);
  $effect.pre(() => {
    const identity = data.accountIdentity ?? { kind: 'hidden' as const };
    untrack(() => state.observeAccountIdentity(identity));
  });
  beforeNavigate(({ to, type, willUnload, shallow, cancel }): void => {
    if (shallow) return;
    const decision = route.navigationDecision(state.exposure, to?.route.id, willUnload);
    if (decision === 'block' || (decision === 'confirm' && (type === 'leave' || !window.confirm('Leave Permissions and lose your unsaved tool exposure changes?')))) {
      cancel();
    }
  });
  afterNavigate(({ shallow }) => {
    if (!shallow) state.activate(route.activeTab, route.requestedGroupId);
  });
  onDestroy(state.dispose);
</script>

<GroupPermissionsPage activeTab={route.activeTab} selectedGroupId={state.selectedGroupId} description={route.description}>
  <GroupPermissionsWorkspace {state}>
    {@render children()}
  </GroupPermissionsWorkspace>
</GroupPermissionsPage>
