<script lang="ts">
  import DashboardPanel from '#lib/components/shared/dashboard/DashboardPanel.svelte';
  import type { Report } from '#lib/dashboard/activity/domain/activity-api.js';
  import type { PanelView } from '#lib/dashboard/activity/panel.svelte.js';
  import { pendingAge, readable, utc } from '#lib/dashboard/activity/presentation.js';
  import PanelStatus from './PanelStatus.svelte';

  let { panel }: { panel: PanelView<Report<'collection'>> } = $props();
</script>

<DashboardPanel title="Collection health" metadata={panel.data ? 'As of ' + utc(panel.data.as_of) : undefined}>
  <PanelStatus {panel} />
  {#if panel.data}
    {@const report = panel.data}
    <dl class="facts">
      <div><dt>Archive</dt><dd>{readable(report.archive_mode)}</dd></div>
      <div><dt>Replay coverage</dt><dd>{report.coverage}</dd></div>
      <div><dt>Gaps</dt><dd>{report.gaps}</dd></div>
      <div><dt>Last receipt</dt><dd>{report.last_receipt_at ? utc(report.last_receipt_at) : 'None'}</dd></div>
      <div><dt>Oldest pending</dt><dd>{report.archive_mode === 'all_signals' ? pendingAge(report.oldest_pending_age_seconds) : 'Not enabled'}</dd></div>
      <div><dt>Unmapped vs idle</dt><dd>{report.dispositions}</dd></div>
    </dl>
    {#each report.receipts as receipt (receipt.signal + receipt.state)}
      <div class="activity-row">
        <span><strong>{readable(receipt.signal)}</strong> · {report.archive_mode === 'logs_only' && receipt.state === 'pending' ? 'archived' : receipt.state}
          <small>{utc(receipt.first_receipt_at)} – {utc(receipt.last_receipt_at)}</small>
        </span>
        <strong>{receipt.count.toLocaleString('en')} {receipt.count === 1 ? 'receipt' : 'receipts'}</strong>
      </div>
    {:else}
      <p>No signals received in this period.</p>
    {/each}
  {/if}
</DashboardPanel>
