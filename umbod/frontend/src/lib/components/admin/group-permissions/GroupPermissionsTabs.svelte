<script lang="ts">
  import SubpageNavigation from '#lib/components/shared/workspace/SubpageNavigation.svelte';
  import { permissionEditorHref, type GroupPermissionsTab } from '#lib/workspace/access-navigation.js';

  let { activeTab, selectedGroupId }: {
    activeTab: GroupPermissionsTab;
    selectedGroupId: string | null;
  } = $props();
</script>

<SubpageNavigation
  links={[
    { id: 'connectors', label: 'Connectors', href: permissionEditorHref('connectors', selectedGroupId) },
    { id: 'skills', label: 'Skills', href: permissionEditorHref('skills', selectedGroupId) },
    { id: 'filesystem', label: 'Filesystem', href: permissionEditorHref('filesystem', selectedGroupId) },
    { id: 'tool-exposure', label: 'Tool exposure', href: permissionEditorHref('tool-exposure', selectedGroupId) }
  ]}
  activeId={activeTab}
  label="Group permission type"
/>
