<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DashboardPanel from '#lib/components/shared/dashboard/DashboardPanel.svelte';
  import type { ActivityState } from '#lib/insights/activity/activity-state.svelte.js';
  import { utc } from '#lib/insights/activity/presentation.js';
  import ActivityControls from './ActivityControls.svelte';
  import ActivityTotals from './ActivityTotals.svelte';
  import CollectionHealth from './CollectionHealth.svelte';
  import Conversations from './Conversations.svelte';
  import McpUsageCharts from './McpUsageCharts.svelte';
  import OperationDetail from './OperationDetail.svelte';
  import OperationList from './OperationList.svelte';
  import PanelStatus from './PanelStatus.svelte';
  import Rankings from './Rankings.svelte';
  import './activity.css';

  let { state }: { state: ActivityState } = $props();
</script>

<section class="personal-activity" aria-label="Activity">
  <h2>Activity</h2>
  <ActivityControls {state} />
  {#if state.message}<div role="status">{state.message}</div>{/if}
  {#if state.selection.view === 'MCP requests'}
    <PanelStatus panel={state.mcp} />
    {#if state.mcp.data}
      <small>Server requests · As of {utc(state.mcp.data.as_of)}</small>
      <McpUsageCharts charts={state.charts} summary={state.mcp.data.summary} />
    {/if}
  {:else if state.selection.view === 'Collection health'}
    <CollectionHealth panel={state.collection} />
  {:else if state.reports}
    {@const reports = state.reports}
    {#if state.selection.view === 'Conversations'}
      <Conversations {reports} selection={state.selection} />
    {:else}
      {#if reports.summary}
        {@const summary = reports.summary}
        <DashboardPanel title="Selection totals" metadata={summary.coverage + ' coverage · As of ' + utc(summary.as_of)}>
          <ActivityTotals totals={summary.totals} expanded={state.selection.view === 'Usage & cost'} />
          {#if summary.totals.operations === 0}<p>No matching operations.</p>{/if}
        </DashboardPanel>
      {/if}
      <Rankings {reports} selection={state.selection} harnesses={state.discovery.data?.items ?? []} />
      {#if state.selection.showOperations}
        <DashboardPanel title="Recent operations">
          <OperationList panel={reports.operations} open={reports.openOperation} />
        </DashboardPanel>
      {/if}
    {/if}
    {#if reports.operationOpen}<OperationDetail {reports} />{/if}
    {#if reports.summary?.totals.operations === 0 || reports.conversations.data?.items.length === 0}
      <div><Button variant="secondary" onclick={() => state.selection.navigate('Collection health')}>Check collection health</Button></div>
    {/if}
  {/if}
</section>
