<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DashboardPanel from '#lib/components/shared/dashboard/DashboardPanel.svelte';
  import { groupLabel, headings } from '#lib/dashboard/activity/presentation.js';
  import type { Reports } from '#lib/dashboard/activity/reports.svelte.js';
  import type { Selection } from '#lib/dashboard/activity/selection.svelte.js';
  import type { Harness } from '#lib/dashboard/activity/domain/activity-schemas.js';
  import PanelStatus from './PanelStatus.svelte';
  import MeasureValue from './MeasureValue.svelte';
  import UsageBreakdown from './UsageBreakdown.svelte';

  let { reports, selection, harnesses }: {
    reports: Reports; selection: Selection; harnesses: readonly Harness[];
  } = $props();
</script>

<div class="comparisons">
  {#each reports.groups as { dimension, panel } (dimension)}
    <DashboardPanel title={headings[dimension]} metadata={panel.data ? panel.data.coverage + ' coverage' : undefined}>
      {#if panel.data}
        {#if !panel.data.items.length}
          <p>No matching groups.</p>
        {:else if dimension === 'day'}
          <div class="series">
            <table aria-label="Daily operations in UTC">
              <thead><tr><th>UTC day</th><th>Operations</th><th>Tools</th></tr></thead>
              <tbody>
                {#each panel.data.items as row (row.key)}
                  <tr><th scope="row">{row.label}</th><td>{row.totals.operations}</td><td>{row.totals.tool_executions}</td></tr>
                {/each}
              </tbody>
            </table>
          </div>
        {:else}
          {#each panel.data.items as row (row.key)}
            <Button class="activity-row" variant="unstyled" onclick={() => selection.narrow(dimension, row)}>
              <strong>{groupLabel(row, dimension, harnesses)}</strong>
              {#if dimension === 'agent'}
                <span>{row.totals.agent_invocations} invocations</span>
              {:else if dimension === 'tool' || dimension === 'outcome'}
                <span>{row.totals.tool_executions} executions
                  <small>{row.totals.outcomes.blocked} blocked · {row.totals.skill_activations} skill activations</small>
                  <MeasureValue measure={row.totals.duration_ms} />
                </span>
              {:else}
                <span>{row.totals.operations} operations · <MeasureValue measure={row.totals.usage.total_tokens} /> tokens
                  {#if dimension === 'harness'}<small>{row.totals.conversations} conversations · {row.totals.tool_executions} tools</small>{/if}
                </span>
              {/if}
            </Button>
            {#if selection.view === 'Usage & cost'}
              <details><summary>Usage for {row.label}</summary><UsageBreakdown usage={row.totals.usage} /></details>
            {/if}
          {/each}
        {/if}
      {/if}
      <PanelStatus {panel} more={!!panel.data?.next_cursor} />
    </DashboardPanel>
  {/each}
</div>
