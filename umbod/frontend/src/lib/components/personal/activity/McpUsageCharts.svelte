<script lang="ts">
  import DashboardRow from '#lib/components/shared/dashboard/DashboardRow.svelte';
  import DashboardColumn from '#lib/components/shared/dashboard/DashboardColumn.svelte';
  import DashboardPanel from '#lib/components/shared/dashboard/DashboardPanel.svelte';
  import OutcomeRing from '#lib/components/shared/dashboard/visualizations/OutcomeRing.svelte';
  import OperationMixChart from '#lib/components/shared/dashboard/visualizations/OperationMixChart.svelte';
  import DailyActivityChart from '#lib/components/shared/dashboard/visualizations/DailyActivityChart.svelte';
  import ToolRankingList from '#lib/components/shared/dashboard/visualizations/ToolRankingList.svelte';
  import type { ActivityChart, OperationChart, OutcomeChart, RankedTool } from '#lib/components/shared/dashboard/visualizations/types.js';

  import type { UsageSummary } from '#lib/usage/usage-schemas.js';

  const kinds = ['tool', 'resource', 'prompt'] as const;
  let { charts, summary }: {
    summary: UsageSummary;
    charts: {
      readonly outcomes: OutcomeChart;
      readonly mix: OperationChart;
      readonly activity: ActivityChart;
      readonly tools: readonly RankedTool[];
    };
  } = $props();
</script>

<DashboardRow>
  <DashboardColumn span={6}>
    <DashboardPanel title="Tool call outcomes" metadata="All tool outcomes">
      <OutcomeRing data={charts.outcomes} />
    </DashboardPanel>
  </DashboardColumn>
  <DashboardColumn span={6}>
    <DashboardPanel title="Operation mix" metadata="Share of all operations">
      <OperationMixChart data={charts.mix} />
    </DashboardPanel>
  </DashboardColumn>
</DashboardRow>
<DashboardRow>
  <DashboardColumn span={7}>
    <DashboardPanel title="Tool activity" metadata={charts.activity.total > 0 ? `${charts.activity.total.toLocaleString('en')} calls` : undefined}>
      <div class="daily-plot">
        <div style:--chart-width={charts.activity.days.length * 8 + 48 + 'px'}>
          <DailyActivityChart data={charts.activity} />
        </div>
      </div>
    </DashboardPanel>
  </DashboardColumn>
  <DashboardColumn span={5}>
    <DashboardPanel title="Most-used tools">
      <ToolRankingList tools={charts.tools} />
    </DashboardPanel>
  </DashboardColumn>
</DashboardRow>
<DashboardPanel title="Request outcomes">
  <div class="series">
    <table aria-label="MCP request outcomes">
      <thead><tr><th>Request</th><th>Successful</th><th>Failed</th><th>Cancelled</th></tr></thead>
      <tbody>
        {#each kinds as kind (kind)}
          {@const totals = summary.totals[kind]}
          <tr><th scope="row">{kind}</th><td>{totals.success}</td><td>{totals.failure}</td><td>{totals.cancelled}</td></tr>
        {/each}
      </tbody>
    </table>
  </div>
  <details>
    <summary>Daily requests · UTC</summary>
    <div class="series">
      <table aria-label="Daily MCP requests">
        <thead><tr><th>Day</th><th>Request</th><th>Successful</th><th>Failed</th><th>Cancelled</th></tr></thead>
        <tbody>
          {#each summary.daily as day (day.date)}
            {#each kinds as kind (kind)}
              {@const counts = day.counts[kind]}
              <tr><th scope="row">{day.date}</th><td>{kind}</td><td>{counts.success}</td><td>{counts.failure}</td><td>{counts.cancelled}</td></tr>
            {/each}
          {/each}
        </tbody>
      </table>
    </div>
  </details>
</DashboardPanel>

<style>
  .daily-plot { overflow-x: auto; }
  .daily-plot > div { min-width: var(--chart-width); }
  table { min-width: max-content; }
</style>
