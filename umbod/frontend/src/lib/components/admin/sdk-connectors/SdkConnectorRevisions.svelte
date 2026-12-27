<script lang="ts">
  import { tick } from 'svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import { nativeDialog } from '#lib/components/shared/dialogs/native-dialog.js';
  import SdkConnectorRevisionReview from './SdkConnectorRevisionReview.svelte';
  import SdkRevisionId from './SdkRevisionId.svelte';
  import { revisionFailureCopy, revisionSchemaWarning } from './sdk-revision-feedback.js';
  import type { SdkRevisionState } from './sdk-revision-state.svelte.js';

  let { state, connectorName, detailHeadingId }: {
    state: SdkRevisionState;
    connectorName: string;
    detailHeadingId: string;
  } = $props();

  const id = $props.id();

  async function focus(...ids: string[]): Promise<void> {
    await tick();
    for (const target of ids) {
      const element = document.getElementById(target);
      if (element && !element.matches(':disabled')) {
        element.focus({ preventScroll: true });
        return;
      }
    }
  }

  async function reload(): Promise<void> {
    await state.reload();
    await focus(`${id}-reload`, detailHeadingId);
  }

  function attachReview(dialog: HTMLDialogElement): () => void {
    const detach = nativeDialog(state.closeReview, () => !state.applying, '[data-dialog-title]')(dialog);
    return () => {
      const restoreFocus = dialog.contains(document.activeElement) || document.activeElement === document.body;
      detach?.();
      if (restoreFocus) void focus(`${id}-inspect`, detailHeadingId);
    };
  }

  function attachConfirmation(dialog: HTMLDialogElement): () => void {
    const detach = nativeDialog(state.cancelConfirmation, () => !state.applying)(dialog);
    return () => {
      const restoreFocus = dialog.contains(document.activeElement) || document.activeElement === document.body;
      detach?.();
      if (restoreFocus) void focus(`${id}-apply`, `${id}-review`);
    };
  }
</script>

<div class="revisions">
  <div class="row">
    <div class="row">
      <strong>{state.availability.phase === 'current' && state.availability.status.installation && !state.availability.status.published ? 'Baseline revision' : 'Live revision'}</strong>
      {#if state.activeRevisionId}
        <SdkRevisionId revisionId={state.activeRevisionId} />
      {:else if state.availability.phase === 'loading'}
        <span role="status">Loading revision status…</span>
      {/if}
      {#if state.pair && !state.refreshFailed && !state.busy}<span class="available">New revision available</span>{/if}
    </div>
    <div class="row">
      {#if state.availability.phase === 'current' ||
        (state.availability.phase === 'failed' && state.availability.reason !== 'expired' && state.availability.reason !== 'denied')}
        <Button id={`${id}-reload`} variant="quiet" size="compact" disabled={state.busy} onclick={reload}>
          {state.refreshFailed ? 'Reload connector detail' : 'Reload revision status'}
        </Button>
      {/if}
      {#if state.canInspect}
        <Button id={`${id}-inspect`} variant="primary" size="compact" aria-haspopup="dialog" onclick={state.inspect}>Review update</Button>
      {/if}
    </div>
  </div>
  {#if state.availability.phase === 'current' && !state.availability.status.published && state.availability.status.installation?.delivery_status === 'pending'}
    <p>Update pending until the baseline revision is published.</p>
  {/if}
  {#if state.availability.phase === 'current' && state.availability.status.installation && state.availability.status.candidate_revision_id}
    <div class="pending">
      <strong>Pending revision</strong>
      <SdkRevisionId revisionId={state.availability.status.candidate_revision_id} />
    </div>
  {/if}
  {#if state.availability.phase === 'failed'}<p class="error" role="alert">{revisionFailureCopy[state.availability.reason]}</p>{/if}
  {#if state.notice}
    <p class={state.notice.kind} role={state.notice.kind === 'success' ? 'status' : 'alert'}>{state.notice.message}</p>
  {/if}
  {#if state.refreshing}
    <p role="status">Refreshing connector detail…</p>
  {:else if state.refreshFailed}
    <p class="error" role="alert">Could not refresh the connector detail. Displayed information may be out of date.</p>
  {/if}
</div>

{#if state.inspection}
  <ModalShell title="Review update" titleId={`${id}-review`} placement="right" closeLabel="Close review"
    close={state.closeReview} closeDisabled={state.applying} dialogAttachment={attachReview}>
    <SdkConnectorRevisionReview inspection={state.inspection} applyId={`${id}-apply`}
      canConfirm={state.canConfirm} applying={state.applying} onconfirm={state.openConfirmation}>
      {#snippet confirmation(schemaChanged)}
        {#if state.confirmation && state.inspection?.phase === 'reviewed'}
          {@const targets = state.inspection.targets}
          {@const candidate = state.confirmation.candidate_revision_id}
          <ModalShell title={`Update ${connectorName}?`} titleId={`${id}-confirm`}
            descriptionId={`${id}-confirm-message`} close={state.cancelConfirmation} closeDisabled={state.applying}
            dialogAttachment={attachConfirmation} --modal-overflow="auto">
            <div id={`${id}-confirm-message`} class="confirmation">
              <p>This will replace the live revision. The connector will stay published, and existing access permissions won’t change.</p>
              <p>New revision ID: <code>{candidate}</code></p>
              {#each targets as target (target.kind)}
                <p><strong>Approve these authentication settings and binding changes:</strong></p>
                {#each target.review.effects as effect (effect.target)}
                  <p class={effect.permanent ? 'error' : undefined}><code>{effect.target}</code>: {effect.summary}</p>
                {/each}
              {/each}
              {#if schemaChanged}<p class="warning"><strong>Tool schemas changed.</strong> {revisionSchemaWarning}</p>{/if}
            </div>
            <div class="actions">
              <Button variant="secondary" data-dialog-cancel disabled={state.applying} onclick={state.cancelConfirmation}>Cancel</Button>
              <LoadingButton label={targets.length ? 'Approve and apply update' : 'Apply update'} loadingLabel="Applying update" loading={state.applying} disabled={!state.canConfirm} onclick={state.confirm} />
            </div>
          </ModalShell>
        {/if}
      {/snippet}
    </SdkConnectorRevisionReview>
  </ModalShell>
{/if}

<style>
  .revisions { background: var(--admin-soft); border: 1px solid var(--admin-border); border-radius: var(--admin-radius); padding: .8rem; }
  .row { align-items: center; display: flex; flex-wrap: wrap; gap: .4rem .65rem; justify-content: space-between; }
  code { font: .82rem var(--admin-mono); overflow-wrap: anywhere; }
  .available { background: var(--admin-accent-soft); border: 1px solid var(--admin-accent-border); border-radius: 999px; color: var(--admin-accent); font-size: .72rem; font-weight: 650; padding: .15rem .5rem; }
  p { color: var(--admin-muted); font-size: .875rem; margin: .65rem 0 0; }
  .pending { align-items: center; display: flex; flex-wrap: wrap; gap: .65rem; margin-top: .65rem; }
  .confirmation { overflow-wrap: anywhere; }
  .error { color: var(--admin-danger); }
  .warning { color: var(--admin-warning-text); }
  .success { color: var(--admin-accent); }
  .actions { border-top: 1px solid var(--admin-border); display: flex; flex-wrap: wrap; gap: .5rem; justify-content: flex-end; margin-top: 1rem; padding-top: 1rem; }
</style>
