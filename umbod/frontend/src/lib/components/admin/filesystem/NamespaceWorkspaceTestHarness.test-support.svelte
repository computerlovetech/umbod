<script lang="ts">
  import AddNamespaceButton from './AddNamespaceButton.svelte';
  import { groupPicker } from '../group-permissions/permission-catalogue.test-support.js';
  import GroupPermissionsPage from '../group-permissions/GroupPermissionsPage.svelte';
  import NamespaceManagement from './NamespaceManagement.svelte';

  import type { NamespaceManagementState } from './namespace-management-state.svelte';

  let { state }: { state: NamespaceManagementState } = $props();
</script>

<GroupPermissionsPage picker={groupPicker} activeTab="filesystem" targetId={null} description="">
  {#snippet actions()}<AddNamespaceButton {state} />{/snippet}
  <NamespaceManagement {state} />

</GroupPermissionsPage>
