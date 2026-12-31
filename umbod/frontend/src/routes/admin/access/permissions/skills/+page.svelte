<script lang="ts">
  import SkillGrantsView from '#lib/components/admin/group-permissions/SkillGrantsView.svelte';
  import { getGroupPermissionsWorkspace } from '#lib/components/admin/group-permissions/group-permissions-context.js';

  const workspace = getGroupPermissionsWorkspace();
</script>

<svelte:head><title>Skills · Permissions</title></svelte:head>

{#if workspace.skills}<SkillGrantsView state={workspace.skills} targetId={workspace.targetId} />{/if}
