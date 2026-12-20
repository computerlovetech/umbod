<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import { identity, readable, utc } from '#lib/dashboard/activity/presentation.js';
  import type { Report } from '#lib/dashboard/activity/domain/activity-api.js';
  import type { PanelView } from '#lib/dashboard/activity/panel.svelte.js';
  import PanelStatus from './PanelStatus.svelte';

  let { panel, open }: { panel: PanelView<Report<'operations'>>; open: (id: string) => void } = $props();
</script>

{#if panel.data}
  <small>{panel.data.coverage} coverage</small>
  {#each panel.data.items as row (row.id)}
    <Button variant="unstyled" class="activity-row" onclick={() => open(row.id)}>
      <span><strong>{readable(row.kind)}</strong> {row.tool ?? row.agent ?? row.model ?? ''}
        <small>{identity(row.harness, row.variant)} · {utc(row.event_time)}</small>
        {#if row.parent_id}<small>Parent: {row.parent_id}</small>{/if}
      </span>
      <span class="outcome">{readable(row.outcome)}</span>
    </Button>
  {:else}
    <p>No matching operations.</p>
  {/each}
{/if}
<PanelStatus {panel} more={!!panel.data?.next_cursor} />
