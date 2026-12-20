<script lang="ts">
  import { resolve } from '$app/paths';
  import { onMount, type Snippet } from 'svelte';
  import type { SetupReviewState } from '#lib/admin/skill-sources/setup-review-state.svelte.js';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';

  type Pending = Extract<SetupReviewState['review'], { status: 'waiting_for_user' }>;
  let { state, editor, selector }: {
    state: SetupReviewState;
    editor: Snippet<[Pending]>;
    selector: (type: Pending['proposal']['source']['type']) => string;
  } = $props();

  const messages = {
    loading: 'Checking setup…',
    missing: 'Setup not found.',
    forbidden: 'You do not have permission to review this setup.',
    signin: 'Sign in again to review this setup.',
    unavailable: 'Could not load this setup.',
    already_saved: 'This setup was already saved. Your changes were not applied.',
    changed: 'The skill source has changed. Request a new setup.',
    expired: 'This setup has expired. Request a new setup.',
    cancelled: 'Setup cancelled.'
  };

  onMount(() => {
    void state.load();
    return state.dispose;
  });
</script>

<section class="setup admin-page">
  <h1 class="admin-title">Review skill source</h1>
  {@render content(state.review)}
</section>

{#snippet content(review: SetupReviewState['review'])}
  {#if review.status === 'waiting_for_user'}
    {@const proposal = review.proposal}
    {#if proposal.action === 'update'}
      <p>Update source <code>{proposal.source_id}</code> · Revision {proposal.expected_configuration_version}</p>
      <p class="warning">Saving may discard a pending preview. Changing the {selector(proposal.source.type)} removes existing group grants.</p>
    {:else}
      <p>Create a skill source</p>
    {/if}
    <fieldset disabled={state.locked} aria-label="Source settings">
      {@render editor(review)}
    </fieldset>
    <p>Expires <time datetime={review.expires_at}>{new Date(review.expires_at).toLocaleString()}</time></p>
    {#if state.uncertain}
      <p role="alert">Could not confirm the outcome. Check status before making another change.</p>
      {@render checkStatus()}
    {:else}
      {#if state.error}<p role="alert">{state.error}</p>{/if}
      <div class="actions">
        <LoadingButton variant="secondary" disabled={state.locked} loading={state.operation === 'cancel'}
          label="Cancel setup" loadingLabel="Cancelling" onclick={state.cancel} />
        <LoadingButton disabled={state.locked} loading={state.operation === 'save'}
          label="Save source" loadingLabel="Saving" onclick={state.save} />
      </div>
    {/if}
  {:else if review.status === 'saved'}
    <p role="status">Skill source saved · Revision {review.configuration_version} · <code>{review.source_id}</code></p>
  {:else}
    <p role="status">{messages[review.status]}</p>
    {#if review.status === 'unavailable' || review.status === 'already_saved'}{@render checkStatus()}{/if}
  {/if}
  {#if review.status === 'saved' || review.status === 'already_saved'}
    <a href={resolve('/admin/skill-sources')}>View saved skill sources</a>
  {/if}
{/snippet}

{#snippet checkStatus()}
  <LoadingButton variant="secondary" loading={state.operation === 'status'} label="Check status" loadingLabel="Checking" onclick={state.load} />
{/snippet}

<style>
  .setup { display: grid; gap: 1rem; width: min(100%, 42rem); margin: 0 auto; padding: clamp(1rem, 5vh, 2rem) 1rem; overflow-wrap: anywhere; }
  p { margin: 0; }
  fieldset { display: grid; gap: .875rem; border: 0; padding: 0; margin: 0; min-width: 0; }
  .actions { display: flex; flex-wrap: wrap; justify-content: space-between; gap: .75rem; }
  .warning { background: var(--admin-warning-bg); color: var(--admin-warning-text); padding: .75rem; border-radius: var(--admin-radius); }
</style>
