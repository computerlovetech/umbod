<script lang="ts">
  import { beforeNavigate } from '$app/navigation';
  import { onMount } from 'svelte';
  import { createReviewApi } from '#lib/components/deletion-review/create-review-state.js';
  import DeletionReview from '#lib/components/deletion-review/DeletionReview.svelte';
  import type { Preparation } from '#lib/components/deletion-review/domain/review.js';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import { DeletionModalState } from './deletion-modal-state.svelte.js';

  let { target, onclose, ondeleted, onstale }: {
    target: Preparation;
    onclose: (unverified: boolean) => void;
    ondeleted: () => void;
    onstale?: (message: string) => void;
  } = $props();

  const titleId = $props.id();
  const modal = new DeletionModalState(createReviewApi(), (unverified) => onclose(unverified), () => ondeleted());

  onMount(() => {
    void modal.prepare(target, onstale);
    return modal.dispose;
  });

  beforeNavigate(({ cancel }) => {
    if (modal.deciding) cancel();
    else modal.dismiss();
  });
</script>

<ModalShell title={'mappings' in target ? 'Review provider group mapping reset' : 'source_id' in target ? 'Review skill source deletion' : 'namespace_id' in target ? 'Review namespace deletion' : 'group_id' in target ? 'Review group deletion' : 'Review connector deletion'} {titleId} close={modal.dismiss}
  closeDisabled={modal.deciding} --modal-overflow="auto" --modal-width="40rem">
  {#if modal.session}
    {#key modal.session}
      <DeletionReview {...modal.session} {titleId} />
    {/key}
  {:else if modal.error}
    <p role="alert">{modal.error}</p>
  {:else}
    <p role="status">Preparing review…</p>
  {/if}
</ModalShell>
