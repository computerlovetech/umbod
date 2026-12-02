<script lang="ts" generics="Item extends { id: string; name: string; iconDataUrl?: string }">
  import { page } from '$app/state';
  import { onMount, type Snippet } from 'svelte';
  import type { UnifiedConnectorKind, UnifiedConnectorRow } from '#lib/admin/unified-connectors.js';
  import ConnectorWorkspaceFrame from './ConnectorWorkspaceFrame.svelte';
  import { getConnectorWorkspaceSidebar, type ConnectorWorkspaceSidebar } from './connector-workspace-sidebar.svelte.js';

  type Props = {
    kind: UnifiedConnectorKind;
    items: readonly Item[];
    unifiedRows?: readonly UnifiedConnectorRow[];
    unavailableKinds?: readonly UnifiedConnectorKind[];
    selectedId?: string;
    detailLabel: string;
    onselect: (item: Item) => void;
    rowForItem: (item: Item) => UnifiedConnectorRow;
    actions: Snippet<[Item]>;
    detail: Snippet;
  };

  let { kind, items, unifiedRows, unavailableKinds = [], selectedId, detailLabel, onselect, rowForItem, actions, detail }: Props = $props();

  const sidebar = getConnectorWorkspaceSidebar();
  const localRows = $derived(items.map(rowForItem));
  const itemsById = $derived(new Map(items.map((item) => [item.id, item])));
  const active: ConnectorWorkspaceSidebar = {
    get kind() { return kind; },
    get items() { return localRows; },
    get selectedId() { return selectedId; },
    get detailLabel() { return detailLabel; },
    onselect: select,
    actions: rowActions
  };
  const capability = $derived((page.shallow?.url ?? page.url).searchParams.get('capability'));
  const showDetail = $derived(items.length > 0 || unavailableKinds.length > 0 || unifiedRows?.some((row) => row.kind !== kind));

  onMount(() => sidebar?.register(page.data.unifiedRows, active));

  function select(connectorId: string): void {
    const item = itemsById.get(connectorId);
    if (item) onselect(item);
  }
</script>

{#snippet rowActions(connectorId: string)}
  {@const item = itemsById.get(connectorId)}
  {#if item}
    {@render actions(item)}
  {/if}
{/snippet}

{#snippet selectedDetail()}
  {#if showDetail}
    {@render detail()}
  {/if}
{/snippet}

{#if sidebar}
  {@render selectedDetail()}
{:else}
  <ConnectorWorkspaceFrame {active} {unifiedRows} {unavailableKinds} {capability} detail={selectedDetail} />
{/if}
