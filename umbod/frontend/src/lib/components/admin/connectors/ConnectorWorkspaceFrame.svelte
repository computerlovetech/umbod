<script lang="ts">
  import { refreshAll } from '$app/navigation';
  import type { Snippet } from 'svelte';
  import { connectorPublicationStatusLabels } from '#lib/admin/connectors.js';
  import { connectorWorkspaceHref, sdkOrigin, sdkDuplicateReference, type UnifiedConnectorKind, type UnifiedConnectorRow } from '#lib/admin/unified-connectors.js';
  import { useToast } from '#lib/components/feedback/index.js';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import { FormPendingState } from '#lib/components/admin/shared/form-pending-state.svelte.js';
  import SplitWorkspace from '#lib/components/patterns/workspace/SplitWorkspace.svelte';
  import ConnectorListEmptyState from './ConnectorListEmptyState.svelte';
  import ConnectorSidebarList from '#lib/components/domains/connectors/ConnectorSidebarList.svelte';
  import type { ConnectorWorkspaceSidebar } from './connector-workspace-sidebar.svelte.js';

  let { active, unifiedRows, unavailableKinds = [], capability, detail }: {
    active?: ConnectorWorkspaceSidebar;
    unifiedRows?: readonly UnifiedConnectorRow[];
    unavailableKinds?: readonly UnifiedConnectorKind[];
    capability: string | null;
    detail: Snippet;
  } = $props();

  const labels = { mcp: 'MCP', sdk: 'SDK' } satisfies Record<UnifiedConnectorKind, string>;
  const items = $derived(active?.items ?? []);
  const sdkInventory = $derived(active?.kind === 'sdk' ? items : unifiedRows ?? []);
  const peerRows = $derived(unifiedRows?.filter((row) => row.kind !== active?.kind));
  const linkedItems = $derived(peerRows?.map((row) => ({
    key: workspaceRowKey(row),
    href: connectorWorkspaceHref(row, capability),
    name: row.name,
    iconDataUrl: row.iconDataUrl,
    label: metadataFor(row)
  })));
  const count = $derived(items.length + (linkedItems?.length ?? 0));
  const unavailableLabels = $derived(unavailableKinds.map((kind) => labels[kind]).join(', '));
  const retry = new FormPendingState();
  const toast = useToast();

  function workspaceRowKey(row: UnifiedConnectorRow): string {
    return `${row.kind}:${row.id}`;
  }

  function metadataFor(row: UnifiedConnectorRow): string {
    if (row.kind !== 'sdk') return `${labels[row.kind]} · ${row.status}`;
    const reference = sdkDuplicateReference(row, sdkInventory);
    const readiness = row.status === 'published' && !row.ready ? ' · Not ready' : '';
    return `${labels.sdk} · ${connectorPublicationStatusLabels[row.status]}${readiness}${reference ? ` · ${reference}` : ''} · ${sdkOrigin(row.installation)}`;
  }

  async function retryInventory(): Promise<void> {
    if (retry.isPending('inventory')) return;
    retry.start('inventory');
    try {
      await refreshAll();
    } catch {
      toast.error('Could not reload connectors.');
    } finally {
      retry.stop('inventory');
    }
  }
</script>

<SplitWorkspace ariaLabel="Connectors workspace" sidebarLabel="Connectors" sidebarHeading="Connectors" {count} detailLabel={active?.detailLabel ?? 'Selected connector detail'} {detail}>
  {#snippet sidebar()}
    {#if unavailableLabels}
      <div class="unavailable">
        <p role="status">Could not load connectors: {unavailableLabels}.</p>
        <LoadingButton label="Try again" loadingLabel="Reloading connectors" loading={retry.isPending('inventory')} variant="secondary" size="compact" onclick={retryInventory} />
      </div>
    {/if}
    {#if count === 0 && !unavailableLabels}
      <ConnectorListEmptyState />
    {:else}
      <ConnectorSidebarList {items} {linkedItems} itemKey={workspaceRowKey} selectedId={active?.selectedId} ariaLabel="Connectors" onselect={(item) => active?.onselect(item.id)}>
        {#snippet metadata(item)}
          <span class="connector-meta">{metadataFor(item)}</span>
        {/snippet}
        {#snippet actions(item)}
          {#if active && item.id === active.selectedId}
            {@render active.actions(item.id)}
          {/if}
        {/snippet}
      </ConnectorSidebarList>
    {/if}
  {/snippet}
</SplitWorkspace>

<style>
  .unavailable p { margin: 0 0 0.5rem; }
  .unavailable { color: var(--admin-muted); font-size: 0.8rem; margin: 0; padding: 0.75rem 1rem; }
</style>
