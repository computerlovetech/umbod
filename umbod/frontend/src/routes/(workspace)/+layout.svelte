<script lang="ts">
  import { page } from '$app/state';
  import { filesystemEnabled } from '#lib/admin/infrastructure/public-configuration.js';
  import WorkspaceFrame from '#lib/components/workspace/WorkspaceFrame.svelte';
  import type { LayoutProps } from './$types';

  let { children, data }: LayoutProps = $props();
</script>

<WorkspaceFrame pathname={page.url.pathname} accountIdentity={data.accountIdentity} filesystemEnabled={filesystemEnabled(data)}>
  {@render children()}
</WorkspaceFrame>
