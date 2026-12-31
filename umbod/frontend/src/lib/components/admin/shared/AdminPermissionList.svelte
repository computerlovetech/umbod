<script lang="ts">
  import type { Snippet } from 'svelte';

  interface Props {
    label: string;
    identityHeading: string;
    accessHeading?: string;
    showActions?: boolean;
    busy?: boolean;
    emptyMessage?: string;
    children: Snippet;
  }

  let { label, identityHeading, accessHeading = 'Access', showActions, busy, emptyMessage, children }: Props = $props();
</script>

<div class="permission-panel">
  <div class={['permission-table', { 'with-actions': showActions }]} role="table" aria-label={label} aria-busy={busy}>
    <div class="permission-header" role="row">
      <div role="columnheader">{identityHeading}</div>
      <div class="secondary-heading" role="columnheader">{accessHeading}</div>
      {#if showActions}<div class="secondary-heading actions-heading" role="columnheader">Actions</div>{/if}
    </div>
    {@render children()}
    {#if emptyMessage}
      <div class="permission-empty" role="row">
        <div role="cell" aria-colspan={showActions ? 3 : 2}>{emptyMessage}</div>
      </div>
    {/if}
  </div>
</div>

<style>
  .permission-panel {
    background: var(--admin-panel);
    border: 1px solid var(--admin-border);
    border-radius: var(--admin-radius-panel);
    container-type: inline-size;
    min-width: 0;
  }

  .permission-table {
    display: grid;
    grid-template-columns: minmax(0, 1fr) max-content;
  }

  .permission-table.with-actions {
    grid-template-columns: minmax(0, 1fr) max-content max-content;
  }

  .permission-header {
    align-items: center;
    background: var(--admin-soft);
    border-start-end-radius: calc(var(--admin-radius-panel) - 1px);
    border-start-start-radius: calc(var(--admin-radius-panel) - 1px);
    color: var(--admin-muted);
    column-gap: 1rem;
    display: grid;
    font-size: 0.8rem;
    font-weight: 650;
    grid-column: 1 / -1;
    grid-template-columns: subgrid;
    padding: 0.9rem 1.15rem;
  }

  .actions-heading { text-align: end; }

  .permission-empty {
    border-top: 1px solid var(--admin-border);
    color: var(--admin-muted);
    grid-column: 1 / -1;
    padding: 1.15rem;
  }

  @container (max-width: 35rem) {
    .permission-table, .permission-table.with-actions { grid-template-columns: minmax(0, 1fr); }
    .permission-header, .permission-empty { padding-inline: 0.7rem; }
    .secondary-heading {
      clip-path: inset(50%);
      height: 1px;
      overflow: hidden;
      position: absolute;
      white-space: nowrap;
      width: 1px;
    }
  }
</style>
