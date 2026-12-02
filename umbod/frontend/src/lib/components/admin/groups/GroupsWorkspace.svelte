<script lang="ts">
  import { onDestroy, untrack } from 'svelte';
  import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
  import type { GroupCatalogue } from '#lib/admin/groups/port.js';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import GroupsManager from './GroupsManager.svelte';
  import { GroupsState } from './groups-state.svelte';
  let { groups, catalogue = adminApi().groups }: { groups: CatalogueGroup[]; catalogue?: GroupCatalogue } = $props();
  const state = untrack(() => new GroupsState(catalogue, groups));
  onDestroy(state.dispose);
</script>

<GroupsManager {state} />
