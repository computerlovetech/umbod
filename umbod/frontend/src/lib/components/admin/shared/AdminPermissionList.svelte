<script lang="ts">
  import type { Snippet } from 'svelte';

  let { label, showAccessHeading, busy, children }: {
    label: string;
    showAccessHeading: boolean;
    busy?: boolean;
    children: Snippet;
  } = $props();
</script>

<div class="permission-list">
  {#if showAccessHeading}
    <div class="access-heading" aria-hidden="true">Access</div>
  {/if}
  <ul aria-label={label} aria-busy={busy} role="list">
    {@render children()}
  </ul>
</div>

<style>
  .permission-list {
    container-type: inline-size;
    display: grid;
    grid-template-columns: minmax(0, 1fr) max-content;
    column-gap: 1rem;
  }
  .access-heading {
    font-size: 0.75rem;
    font-weight: 600;
    grid-column: 2;
    padding-bottom: 0.5rem;
  }
  ul {
    display: grid;
    grid-column: 1 / -1;
    grid-template-columns: subgrid;
    list-style: none;
    margin: 0;
    padding: 0;
  }
  @container (max-width: 35rem) {
    ul { grid-template-columns: minmax(0, 1fr); }
    .access-heading { grid-column: 1 / -1; }
  }
</style>
