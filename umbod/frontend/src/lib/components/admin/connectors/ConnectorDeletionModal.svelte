<script lang="ts">
  import { beforeNavigate } from '$app/navigation';
  import { untrack } from 'svelte';
  import { createReviewApi } from '#lib/components/deletion-review/create-review-state.js';
  import DeletionReview from '#lib/components/deletion-review/DeletionReview.svelte';
  import type { Connector } from '#lib/components/deletion-review/domain/review.js';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import { ConnectorDeletionModalState } from './connector-deletion-modal-state.svelte.js';

  let { connectorKind, connectorId, onclose, ondeleted }: {
    connectorKind: Connector['connector_kind'];
    connectorId: string;
    onclose: () => void;
    ondeleted: () => void;
  } = $props();

  const titleId = $props.id();
  const modal = new ConnectorDeletionModalState(createReviewApi().reviews, () => onclose(), () => ondeleted());

  $effect(() => {
    const kind = connectorKind;
    const id = connectorId;
    untrack(() => { void modal.prepare(kind, id); });
    return modal.dispose;
  });

  beforeNavigate(({ cancel }) => {
    if (modal.deciding) cancel();
    else modal.dismiss();
  });
</script>

<ModalShell title="Review connector deletion" {titleId} close={modal.dismiss}
  closeDisabled={modal.deciding} --modal-overflow="auto" --modal-width="40rem">
  {#if modal.session}
    {#key modal.session}
      <DeletionReview {...modal.session} {titleId} />
    {/key}
  {:else if modal.error}
    <p role="alert">{modal.error}</p>
  {:else}
    <p role="status">Preparing deletion review…</p>
  {/if}
</ModalShell>
