<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import { detailDialog } from './detail-dialog.js';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import DashboardPanel from '#lib/components/shared/dashboard/DashboardPanel.svelte';
  import { identity, utc } from '#lib/dashboard/activity/presentation.js';
  import type { Reports } from '#lib/dashboard/activity/reports.svelte.js';
  import type { Selection } from '#lib/dashboard/activity/selection.svelte.js';
  import ActivityTotals from './ActivityTotals.svelte';
  import OperationList from './OperationList.svelte';
  import PanelStatus from './PanelStatus.svelte';

  let { reports, selection }: { reports: Reports; selection: Selection } = $props();
  const id = $props.id();
</script>

<DashboardPanel title="Conversations" metadata={reports.conversations.data?.coverage}>
  <form class="controls" onsubmit={(event) => {
    event.preventDefault();
    const query = new FormData(event.currentTarget).get('q');
    if (typeof query === 'string') selection.find(query);
  }}>
    <input type="search" aria-label="Reference or harness name" placeholder="Reference or harness name" name="q" maxlength="128" value={selection.search} />
    <Button type="submit" variant="secondary">Search</Button>
  </form>
  {#if reports.conversations.data}
    {#each reports.conversations.data.items as row (row.id)}
      <Button variant="unstyled" class="activity-row" onclick={() => reports.openConversation(row.id)}>
        <span><strong>{row.display_reference}</strong> · {identity(row.harness, row.variant)}
          <small>{utc(row.last_seen_at)}</small>
        </span>
        <span>{row.totals.operations} operations · {row.totals.tool_executions} tools</span>
      </Button>
    {:else}
      <p>No matching conversations.</p>
    {/each}
  {/if}
  <PanelStatus panel={reports.conversations} more={!!reports.conversations.data?.next_cursor} />
</DashboardPanel>

{#if reports.conversationOpen}
  <ModalShell title="Filtered conversation" titleId={id} placement="right" close={reports.closeConversation} closeLabel="Back" dialogAttachment={detailDialog(reports.closeConversation)}>
    <div class="detail-body">
      <Button variant="secondary" size="compact" onclick={reports.closeConversation}>Back</Button>
      <PanelStatus panel={reports.conversation} />
      {#if reports.conversation.data}
        {@const row = reports.conversation.data.conversation}
        <h3>{row.display_reference} · {identity(row.harness, row.variant)}</h3>
        <small>{utc(row.first_seen_at)} – {utc(row.last_seen_at)} · {reports.conversation.data.coverage} coverage</small>
        <ActivityTotals totals={row.totals} />
      {/if}
      <h3>Matching operations · oldest first</h3>
      <OperationList panel={reports.timeline} open={reports.openOperation} />
    </div>
  </ModalShell>
{/if}
