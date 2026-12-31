<script lang="ts">
  import GroupExposureView from '#lib/components/admin/group-permissions/GroupExposureView.svelte';
  import { getGroupPermissionsWorkspace } from '#lib/components/admin/group-permissions/group-permissions-context.js';

  const workspace = getGroupPermissionsWorkspace();
</script>

<svelte:head><title>Tool exposure · Permissions</title></svelte:head>

{#if workspace.exposure}
  <GroupExposureView state={workspace.exposure} />

{/if}
