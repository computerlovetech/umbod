<script lang="ts">
  import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
  import type { Snippet } from 'svelte';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import { beforeNavigate, goto } from '$app/navigation';
  import { page } from '$app/state';
  import GroupPermissionsPage from '#lib/components/admin/group-permissions/GroupPermissionsPage.svelte';
  import GroupPermissionsWorkspace from '#lib/components/admin/group-permissions/GroupPermissionsWorkspace.svelte';
  import { BrowserGroupPermissionsLoader } from '#lib/components/admin/group-permissions/group-permissions-loader.js';

  import { GroupPermissionsRouteState } from '#lib/components/admin/group-permissions/group-permissions-route-state.svelte.js';
  import { GroupPermissionsWorkspaceState } from '#lib/components/admin/group-permissions/group-permissions-workspace-state.svelte.js';
  import { PermissionWorkspace } from '#lib/components/admin/group-permissions/permission-workspace.svelte.js';
  import { setGroupPermissionsWorkspace } from '#lib/components/admin/group-permissions/group-permissions-context.js';

  import type { LayoutData } from './$types';

  let { data, children }: { data: LayoutData; children: Snippet } = $props();
  const route = new GroupPermissionsRouteState(() => new URL(page.url.href), () => data.permissionPickers);
  const api = adminApi();
  const loader = new BrowserGroupPermissionsLoader(api.permissionTargets);
  function groups(): CatalogueGroup[] {
    const { permissionGroups }: { permissionGroups?: CatalogueGroup[] } = page.data;
    return permissionGroups ?? [];
  }
  function navigate(id: string): void {
    void goto(route.selectionHref(id), { reset: false, state: page.state }).catch(() => undefined);
  }
  const workspace = new PermissionWorkspace(
    route, () => data.accountIdentity, groups,
    (recipient) => new GroupPermissionsWorkspaceState(recipient, loader, api.permissionTargets, api.skillSources),
    (picker) => ({ directory: picker.directory(api), api: api.permissionTargets, loader, sources: api.skillSources }),
    navigate
  );
  setGroupPermissionsWorkspace(workspace);
  $effect.pre(workspace.activate);
  beforeNavigate(({ to, type, willUnload, shallow, cancel }): void => {
    if (shallow) return;
    const decision = route.navigationDecision({ saving: workspace.busy, dirty: workspace.dirty }, to?.route.id, willUnload, to?.url);
    if (decision === 'block' || (decision === 'confirm' && (type === 'leave' || !window.confirm('Discard your unsaved permission changes?')))) {
      cancel();
    }
  });
</script>

{#if route.selection.picker}
  <GroupPermissionsPage picker={route.selection.picker} activeTab={route.activeTab} targetId={workspace.targetId} description={route.description}>
    <GroupPermissionsWorkspace picker={route.selection.picker}>
      {@render children()}
    </GroupPermissionsWorkspace>
  </GroupPermissionsPage>
{:else}
  <p role="alert">This permission target is unavailable.</p>
{/if}
