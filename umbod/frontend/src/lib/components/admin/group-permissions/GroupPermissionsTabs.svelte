<script lang="ts">
  import type { GroupPermissionsInitialTarget } from '#lib/admin/group-permissions.js';
  import SubpageNavigation from '#lib/components/shared/workspace/SubpageNavigation.svelte';
  import { permissionEditorHref, type GroupPermissionsTab } from '#lib/workspace/access-navigation.js';

  let { activeTab, selectedGroupId, target, filesystemEnabled = true }: {
    activeTab: GroupPermissionsTab;
    selectedGroupId: string | null;
    target: GroupPermissionsInitialTarget | null;
    filesystemEnabled?: boolean;
  } = $props();
</script>

<SubpageNavigation
  links={[
    { id: 'connectors', label: 'Connectors', href: permissionEditorHref('connectors', selectedGroupId, target) },
    ...(filesystemEnabled ? [{ id: 'filesystem', label: 'Filesystem', href: permissionEditorHref('filesystem', selectedGroupId) }] : [])
  ]}
  activeId={activeTab}
  label="Group permission type"
/>
