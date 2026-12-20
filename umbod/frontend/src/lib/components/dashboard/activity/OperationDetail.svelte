<script lang="ts">
  import { detailDialog } from './detail-dialog.js';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import { detailFields, duration } from '#lib/dashboard/activity/presentation.js';
  import type { Reports } from '#lib/dashboard/activity/reports.svelte.js';
  import PanelStatus from './PanelStatus.svelte';
  import UsageBreakdown from './UsageBreakdown.svelte';

  let { reports }: { reports: Reports } = $props();
  const id = $props.id();
</script>

<ModalShell title="Operation details" titleId={id} placement="right" close={reports.back} closeLabel="Back" dialogAttachment={detailDialog(reports.back)}>
  <div class="detail-body">
    <Button variant="secondary" size="compact" onclick={reports.back}>Back</Button>
    <PanelStatus panel={reports.operation} />
    {#if reports.operation.data}
      {@const data = reports.operation.data}
      <small>{data.coverage} coverage</small>
      <dl class="facts">
        {#each detailFields(data.operation) as [key, value] (key)}
          <div><dt>{key}</dt><dd>{value}</dd></div>
        {/each}
        <div><dt>Duration</dt><dd>
          {#if data.operation.duration_ms === null}<span role="img" aria-label="Duration not observed">—</span>
          {:else}{duration(data.operation.duration_ms)}{/if}
        </dd></div>
      </dl>
      <UsageBreakdown usage={data.usage} />
      {#each data.related_ids as related (related)}
        <Button variant="secondary" onclick={() => reports.openOperation(related)}>Related event · {related}</Button>
      {/each}
    {/if}
  </div>
</ModalShell>
