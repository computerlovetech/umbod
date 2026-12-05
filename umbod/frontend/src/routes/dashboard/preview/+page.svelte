<script lang="ts">
  import { filesystemEnabled } from '#lib/admin/infrastructure/public-configuration.js';
  import DashboardPreview from '#lib/components/dashboard/design-preview/DashboardPreview.svelte';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
</script>

<DashboardPreview filesystemEnabled={filesystemEnabled(data)} />
