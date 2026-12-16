<script lang="ts" generics="Item extends { id: string; name: string; iconDataUrl?: string }">
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import type { Snippet } from 'svelte';
  import type { ResolvedPathname } from '$app/types';
  import ConnectorIcon from '#lib/components/domains/connectors/ConnectorIcon.svelte';

  type LinkItem = { key: string; href: ResolvedPathname; name: string; iconDataUrl?: string; label: string };

  type Props = {
    items: readonly Item[];
    linkedItems?: readonly LinkItem[];
    itemKey?: (item: Item) => string;
    selectedId?: string;
    ariaLabel: string;
    onselect: (item: Item) => void;
    metadata: Snippet<[Item]>;
    actions: Snippet<[Item]>;
  };

  let { items, linkedItems, itemKey = (item) => item.id, selectedId, ariaLabel, onselect, metadata, actions }: Props = $props();
  const localRows = $derived(items.map((item) => ({ key: itemKey(item), name: item.name, iconDataUrl: item.iconDataUrl, item })));
  const rows = $derived(linkedItems === undefined
    ? localRows
    : [...localRows, ...linkedItems.map((link) => ({ key: link.key, name: link.name, iconDataUrl: link.iconDataUrl, link }))]
        .sort((left, right) => left.name.localeCompare(right.name) || left.key.localeCompare(right.key)));
</script>

<ul class="connector-list" aria-label={ariaLabel}>
  {#each rows as row (row.key)}
    <li class={['connector-row', 'item' in row && selectedId === row.item.id && 'connector-row-selected']}>
      <span class="row-icon"><ConnectorIcon label={row.name} dataUrl={row.iconDataUrl} /></span>
      {#if 'item' in row}
        {@const item = row.item}
        <Button variant="unstyled" type="button" aria-pressed={selectedId === item.id} onclick={() => onselect(item)}>
          <span class="connector-copy">
            <span class="connector-name">{item.name}</span>
            {@render metadata(item)}
          </span>
        </Button>
        {@render actions(item)}
      {:else}
        <a href={row.link.href}>
          <span class="connector-copy">
            <span class="connector-name">{row.link.name}</span>
            <span class="connector-meta">{row.link.label}</span>
          </span>
        </a>
      {/if}
    </li>
  {/each}
</ul>

<style>
  .connector-list { list-style: none; margin: 0; padding: 0; }
  .connector-list li { border-top: 1px solid var(--admin-border); }
  .connector-row { align-items: center; display: flex; position: relative; }
  .row-icon { display: flex; inset-block-start: 15px; inset-inline-start: 16px; pointer-events: none; position: absolute; }
  .connector-row:hover { background: var(--admin-hover); }
  .connector-row-selected, .connector-row-selected:hover { background: var(--admin-accent-soft); box-shadow: inset 2px 0 0 var(--admin-accent); }
  .connector-list .connector-row > a, .connector-list .connector-row > :global(button) { align-items: flex-start; background: transparent; border: 0; color: var(--admin-ink); cursor: pointer; display: flex; font: inherit; min-height: 50px; min-width: 0; padding: 15px 16px; padding-inline-start: calc(36px + 0.6rem); text-align: left; width: 100%; }
  .connector-row > a { box-sizing: border-box; text-decoration: none; }
  .connector-copy { min-width: 0; display: grid; gap: 0.25rem; }
  .connector-name { overflow-wrap: anywhere; font-size: 13px; font-weight: 600; }
  :global(.connector-meta) { color: var(--admin-muted); font-size: 11px; overflow-wrap: anywhere; }
</style>
