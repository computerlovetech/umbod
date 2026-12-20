<script lang="ts">
  import NamespacePermissions from '../filesystem/NamespacePermissions.svelte';
  import AdminShell from '../AdminShell.svelte';
  import GroupPermissionsPage from './GroupPermissionsPage.svelte';
  import GroupPermissionsWorkspace from './GroupPermissionsWorkspace.svelte';
  import GroupPermissionsManager from './GroupPermissionsManager.svelte';
  import GroupExposureView from './GroupExposureView.svelte';
  import SkillGrantsView from './SkillGrantsView.svelte';
  import type { GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
  import type { GroupPermissionsWorkspaceState } from './group-permissions-workspace-state.svelte';

  let { state, tab }: { state: GroupPermissionsWorkspaceState; tab: GroupPermissionsTab } = $props();
</script>

<AdminShell activeItem="access" accountIdentity={{ kind: 'hidden' }} navigationScope="/admin/access">
  <GroupPermissionsPage activeTab={tab} selectedGroupId={state.selectedGroupId} description="Assign group permissions.">
    <GroupPermissionsWorkspace {state}>
      {#if tab === 'connectors'}
        {#if state.connectors}<GroupPermissionsManager state={state.connectors} />{/if}
      {:else if tab === 'tool-exposure'}
        {#if state.exposure}<GroupExposureView state={state.exposure} />{/if}
      {:else if tab === 'skills'}
        <SkillGrantsView state={state.skills} groupId={state.selectedGroupId} />
      {:else}
        <NamespacePermissions state={state.namespaces} />
      {/if}
    </GroupPermissionsWorkspace>
  </GroupPermissionsPage>
</AdminShell>
