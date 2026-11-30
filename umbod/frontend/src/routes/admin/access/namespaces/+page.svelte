<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import AddNamespaceButton from '#lib/components/admin/filesystem/AddNamespaceButton.svelte';
  import NamespaceManagement from '#lib/components/admin/filesystem/NamespaceManagement.svelte';
  import { NamespaceManagementState } from '#lib/components/admin/filesystem/namespace-management-state.svelte.js';
  import SubpageContainer from '#lib/components/shared/workspace/SubpageContainer.svelte';
  import type { PageData } from './$types';

  let { data }: { data: PageData } = $props();
  const state = new NamespaceManagementState(adminApi().namespaces, (): null => null);

  $effect.pre(() => {
    const identity = data.accountIdentity ?? { kind: 'hidden' as const };
    untrack(() => state.observeAccountIdentity(identity));
  });

  onMount(() => {
    void state.ensureLoaded();
    return state.dispose;
  });
</script>

<svelte:head><title>Shared namespaces · Administration</title></svelte:head>

<SubpageContainer title="Shared namespaces" headingLevel={2} lede="Manage shared storage used by your groups.">
  {#snippet actions()}<AddNamespaceButton {state} />{/snippet}
  <NamespaceManagement {state} />
</SubpageContainer>
