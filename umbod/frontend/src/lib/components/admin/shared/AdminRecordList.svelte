<script lang="ts" generics="T">
  import type { Snippet } from 'svelte';

  interface Props {
    items: readonly T[];
    keyOf: (item: T) => string;
    label: string;
    recordHeading: string;
    detailHeading: string;
    emptyMessage: string;
    identity: Snippet<[T]>;
    detail: Snippet<[T]>;
    secondary?: Snippet<[T]>;
    secondaryHeading?: string;
    actionsHeading?: string;
    actions: Snippet<[T]>;
    expandedContent?: Snippet<[T]>;
    busy?: boolean;
    striped?: boolean;
  }

  let { items, keyOf, label, recordHeading, detailHeading, emptyMessage, identity, detail, secondary, secondaryHeading, actionsHeading = 'Actions', actions, expandedContent, busy, striped }: Props = $props();
</script>

<div class="record-panel" class:extended={!!secondary}>
  <div class="record-header" aria-hidden="true">
    <span>{recordHeading}</span>
    <span class="detail-heading">{detailHeading}</span>
    {#if secondary}<span class="secondary-heading">{secondaryHeading}</span>{/if}
    <span class="actions-heading">{actionsHeading}</span>
  </div>
  <ul class:striped aria-label={label} aria-busy={busy} role="list">
    {#each items as item (keyOf(item))}
      <li>
        <div class="record-row">
          <div class="record-identity">{@render identity(item)}</div>
          <div class="record-detail">{@render detail(item)}</div>
          {#if secondary}<div class="record-secondary">{@render secondary(item)}</div>{/if}
          <div class="record-actions">{@render actions(item)}</div>
        </div>
        {@render expandedContent?.(item)}
      </li>
    {:else}
      <li class="empty">{emptyMessage}</li>
    {/each}
  </ul>
</div>

<style>
  .record-panel {
    background: var(--admin-panel);
    border: 1px solid var(--admin-border);
    border-radius: var(--admin-radius-panel);
    container-type: inline-size;
    min-width: 0;
  }

  ul {
    list-style: none;
    margin: 0;
    padding: 0;
  }

  .record-header,
  .record-row {
    align-items: center;
    display: grid;
    gap: 1rem;
    grid-template-columns: minmax(0, 1fr) minmax(8rem, 25%) var(--record-actions-width, 5.5rem);
    padding: 0.9rem 1.15rem;
  }

  .extended .record-header, .extended .record-row {
    grid-template-columns: minmax(0, 1fr) minmax(8rem, 21%) 6rem var(--record-actions-width, 5.5rem);
  }

  .record-header {
    background: var(--admin-soft);
    border-start-end-radius: calc(var(--admin-radius-panel) - 1px);
    border-start-start-radius: calc(var(--admin-radius-panel) - 1px);
    color: var(--admin-muted);
    font-size: 0.8rem;
    font-weight: 650;
  }

  li {
    border-top: 1px solid var(--admin-border);
  }

  .striped > li:nth-child(even) {
    background: var(--admin-row-stripe);
  }

  .striped > li:last-child {
    border-end-end-radius: calc(var(--admin-radius-panel) - 1px);
    border-end-start-radius: calc(var(--admin-radius-panel) - 1px);
  }

  .record-header > span,
  .record-identity,
  .record-detail {
    min-width: 0;
    overflow-wrap: anywhere;
  }

  .actions-heading {
    text-align: end;
  }

  .record-actions {
    align-items: center;
    display: flex;
    flex-wrap: wrap;
    gap: 0.55rem;
    justify-content: flex-end;
  }

  .empty {
    color: var(--admin-muted);
    padding: 1.15rem;
  }

  @container (max-width: 39rem) {
    .extended .record-header, .extended .record-row {
      grid-template-columns: minmax(0, 1fr) var(--record-actions-width, 5.5rem);
      gap: .35rem .55rem;
      padding-inline: .7rem;
    }
    .extended .detail-heading, .secondary-heading { display: none; }
    .extended .record-detail, .record-secondary { grid-column: 1; }
    .extended .record-actions { grid-column: 2; grid-row: 1 / 4; }
  }

  @container (max-width: 28.75rem) {
    .record-header,
    .record-row {
      gap: 0.55rem;
      grid-template-columns: minmax(0, 1fr) 5.5rem;
      padding-inline: 0.7rem;
    }

    .detail-heading {
      display: none;
    }

    .record-detail {
      grid-row: 2;
    }

    .record-actions {
      grid-column: 2;
      grid-row: 1 / 3;
    }
  }
</style>
