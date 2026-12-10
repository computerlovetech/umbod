<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { Attachment } from 'svelte/attachments';

  let {
    'aria-label': ariaLabel,
    method = 'POST',
    operation,
    enctype,
    onsubmit,
    enhance,
    fields,
    actions
  }: {
    'aria-label'?: string;
    method?: 'GET' | 'POST';
    operation?: string;
    enctype?: 'application/x-www-form-urlencoded' | 'multipart/form-data' | 'text/plain';
    onsubmit?: (event: SubmitEvent) => void;
    enhance?: Attachment<HTMLFormElement>;
    fields: Snippet;
    actions?: Snippet;
  } = $props();
</script>

{#snippet content()}
  <div class="fields">
    {@render fields()}
  </div>
  {#if actions}
    <footer>
      {@render actions()}
    </footer>
  {/if}
{/snippet}

<form aria-label={ariaLabel} {method} data-operation={operation} {enctype} {onsubmit} {@attach enhance}>
  {@render content()}
</form>

<style>
  form {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-height: 0;
  }

  .fields {
    align-content: start;
    display: grid;
    grid-auto-rows: max-content;
    gap: var(--form-gap, 1rem);
    margin-top: var(--form-margin-top, 1.25rem);
    min-height: 0;
    overflow-y: auto;
    padding: 6px;
    scroll-padding: 6px;
  }

  footer {
    align-items: center;
    background: var(--admin-panel);
    border-top: 1px solid var(--admin-border);
    display: flex;
    flex: none;
    gap: 0.75rem;
    justify-content: flex-end;
    margin-top: var(--form-actions-margin-top, 1rem);
    padding-top: 1rem;
  }
</style>
