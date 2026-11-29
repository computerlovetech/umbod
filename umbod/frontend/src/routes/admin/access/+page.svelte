<script lang="ts">
  import GroupsWorkspace from '#lib/components/admin/groups/GroupsWorkspace.svelte';
  import type { PageData } from './$types';
  let { data }: { data: PageData } = $props();
</script>

<svelte:head><title>Groups · Administration</title></svelte:head>
{#key data.groups}<GroupsWorkspace groups={data.groups} />{/key}
