<script lang="ts">
  import type { Totals } from '#lib/dashboard/activity/domain/activity-schemas.js';
  import { readable } from '#lib/dashboard/activity/presentation.js';
  import MeasureValue from './MeasureValue.svelte';
  import UsageBreakdown from './UsageBreakdown.svelte';

  let { totals, expanded = false }: { totals: Totals; expanded?: boolean } = $props();
</script>

<dl class="facts prominent">
  <div><dt>Operations</dt><dd>{totals.operations.toLocaleString('en')}</dd></div>
  <div><dt>Conversations</dt><dd>{totals.conversations.toLocaleString('en')}</dd></div>
  <div><dt>Agent invocations</dt><dd>{totals.agent_invocations.toLocaleString('en')}</dd></div>
  <div><dt>Tool executions</dt><dd>{totals.tool_executions.toLocaleString('en')}</dd></div>
  <div><dt>Skill activations</dt><dd>{totals.skill_activations.toLocaleString('en')}</dd></div>
  <div><dt>Permissions</dt><dd>{totals.permissions.toLocaleString('en')}</dd></div>
  <div><dt>Total tokens</dt><dd><MeasureValue measure={totals.usage.total_tokens} /></dd></div>
</dl>
<dl class="facts">
  {#each Object.entries(totals.outcomes) as [key, count] (key)}
    <div><dt>{readable(key)}</dt><dd>{count.toLocaleString('en')}</dd></div>
  {/each}
  <div><dt>Failure rate</dt><dd>
    {#if totals.failure_rate === null}<span role="img" aria-label="No eligible executions">—</span>
    {:else}{(totals.failure_rate * 100).toFixed(1)}%{/if}
  </dd></div>
  <div><dt>Avg. duration</dt><dd><MeasureValue measure={totals.duration_ms} /></dd></div>
</dl>
<details open={expanded}>
  <summary>Usage & cost</summary>
  <UsageBreakdown usage={totals.usage} />
</details>
