<script lang="ts">
  import type { Snippet } from 'svelte';

  interface Props {
    name: string;
    description: string;
    icon?: Snippet;
    summary?: Snippet;
    access?: Snippet;
    accessHeading?: string;
    actions?: Snippet;
    details?: { id: string; expanded: boolean; content: Snippet };
  }

  let { name, description, icon, summary, access, accessHeading = 'Access', actions, details }: Props = $props();
</script>

<div class="row" role="row">
  <div class="identity" role="rowheader">
    {@render icon?.()}
    <div class="copy">
      <span class="name">{name}</span>
      {#if description}<p>{description}</p>{/if}
      {@render summary?.()}
    </div>
  </div>
  <div class="access" role="cell">
    {#if access}
      <span class="stacked-label" aria-hidden="true">{accessHeading}</span>
      {@render access()}
    {/if}
  </div>
  {#if actions}
    <div class="actions" role="cell">
      <span class="stacked-label" aria-hidden="true">Actions</span>
      {@render actions()}
    </div>
  {/if}
</div>
{#if details}
  <div class="details" role="row" id={details.id} hidden={!details.expanded}>
    {#if details.expanded}
      <div role="cell" aria-colspan={actions ? 3 : 2}>
        {@render details.content()}
      </div>
    {/if}
  </div>
{/if}

<style>
  .row {
    align-items: center;
    border-top: 1px solid var(--admin-border);
    display: grid;
    gap: 1rem;
    grid-column: 1 / -1;
    grid-template-columns: subgrid;
    padding: 0.9rem 1.15rem;
  }

  .row:nth-child(even of .row),
  .row:nth-child(even of .row) + .details {
    background: var(--admin-row-stripe);
  }

  .row:nth-last-child(1 of .row):not(:has(+ .details:not([hidden]))),
  .details:last-child {
    border-end-end-radius: calc(var(--admin-radius-panel) - 1px);
    border-end-start-radius: calc(var(--admin-radius-panel) - 1px);
  }

  .identity { align-items: center; display: flex; gap: 0.75rem; min-width: 0; }
  .copy { min-width: 0; overflow-wrap: anywhere; }
  .name { font-size: 0.9375rem; font-weight: 600; }
  p { color: var(--admin-muted); font-size: 0.875rem; margin: 0.35rem 0 0; white-space: pre-wrap; }
  .access, .actions { min-width: 0; }
  .stacked-label { display: none; }
  .actions {
    --permission-actions-alignment: end;
    justify-self: var(--permission-actions-alignment);
  }
  .details { grid-column: 1 / -1; min-width: 0; padding: 0 1.15rem 1rem; }

  @container (max-width: 35rem) {
    .row { row-gap: 0.55rem; }
    .row, .details { padding-inline: 0.7rem; }
    .access, .actions { justify-self: start; max-width: 100%; }
    .actions { --permission-actions-alignment: start; }
    .access:empty { position: absolute; }
    .stacked-label {
      color: var(--admin-muted);
      display: block;
      font-size: 0.8rem;
      font-weight: 650;
      margin-block-end: 0.25rem;
    }
  }
</style>
