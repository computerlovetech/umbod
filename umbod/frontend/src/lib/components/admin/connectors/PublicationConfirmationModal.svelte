<script lang="ts">
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';

  type Props = {
    open: boolean;
    title: string;
    message: string;
    confirmLabel: string;
    cancelLabel?: string;
    onconfirm: () => void;
    oncancel: () => void;
  };

  let { open, title, message, confirmLabel, cancelLabel = 'Cancel', onconfirm, oncancel }: Props = $props();
</script>

{#if open}
  <ModalShell
    {title}
    titleId="publication-confirmation-title"
    descriptionId="publication-confirmation-message"
    close={oncancel}
  >
    <p id="publication-confirmation-message">{message}</p>
    <div class="actions">
      <Button variant="secondary" data-dialog-cancel onclick={oncancel}>{cancelLabel}</Button>
      <Button onclick={onconfirm}>{confirmLabel}</Button>
    </div>
  </ModalShell>
{/if}

<style>
  p {
    color: var(--admin-muted);
    font-size: 14px;
    line-height: 1.55;
    margin: 1rem 0 0;
  }

  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    justify-content: flex-end;
    border-top: 1px solid var(--admin-border);
    padding-top: 1rem;
    margin-top: 1.5rem;
  }

</style>
