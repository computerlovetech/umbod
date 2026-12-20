<script lang="ts">
  import { page } from '$app/state';
  import DashboardReports from '#lib/components/agent-behaviour/DashboardReports.svelte';
</script>

<svelte:head><title>Agent behaviour · Dashboard · Umbod</title></svelte:head>
<DashboardReports reportId={page.url.searchParams.get('report')} />
