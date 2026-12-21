<script lang="ts">
  import { flushSync, untrack } from 'svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import { createReviewState } from './create-review-state.js';
  import type { ReviewState } from './review-state.svelte.js';
  import type { Inspection } from './domain/review.js';

  let { interactionId, operation, mechanism, state = createReviewState(), titleId }: Inspection & {
    state?: ReviewState;
    titleId?: string;
  } = $props();
  const id = $props.id();
  const resource = $derived((state.review?.operation ?? operation)?.replace('delete_', ''));

  $effect(() => {
    const reference = { interactionId, operation, mechanism };
    untrack(() => state.open(reference));
    return state.close;
  });

  function resume(event: PageTransitionEvent): void {
    if (event.persisted) state.open({ interactionId, operation, mechanism });
  }

  function deadline(value: string): string {
    return new Intl.DateTimeFormat(undefined, {
      dateStyle: 'medium', timeStyle: 'long'
    }).format(Date.parse(value));
  }
</script>

<svelte:window onpagehide={() => flushSync(state.close)} onpageshow={resume} />

<section aria-labelledby={titleId ?? id} class={{ inset: !!titleId }}>
  {#if !titleId}
    <header>
      <p>Umbod · Administration</p>
      <h1 {id}>{resource ? `Review ${resource} deletion` : 'Review deletion'}</h1>
    </header>
  {/if}
  {#if state.review}
    {@const target = state.review.target}
    <div class="identity">
      {#if 'namespace_id' in target}
        <h2><bdi>{target.name}</bdi></h2>
        <dl>
          <dt>Namespace ID</dt><dd><code>{target.namespace_id}</code></dd>
          <dt>Policy revision</dt><dd>{target.revision}</dd>
          <dt>Root revision</dt><dd>{target.root_revision}</dd>
        </dl>
      {:else if 'group_id' in target}
        <h2><bdi>{target.label}</bdi></h2>
        <dl>
          <dt>Group ID</dt><dd><code><bdi>{JSON.stringify(target.group_id)}</bdi></code></dd>
          <dt>Revision</dt><dd>{target.revision}</dd>
        </dl>
      {:else}
        <h2><bdi>{target.display_name || target.connector_id}</bdi></h2>
        <dl>
          <dt>Connector ID</dt><dd><code><bdi>{target.connector_id}</bdi></code></dd>
          <dt>Type</dt><dd>{target.connector_kind === 'portable' ? 'Portable' : 'Downstream MCP'}</dd>
          <dt>Access</dt><dd>{target.personal ? 'Personal' : 'Shared'}</dd>
          <dt>Publication</dt><dd>{target.published ? 'Published' : 'Unpublished'}</dd>
        </dl>
      {/if}
    </div>
    {#if state.ready}
      <div>
        <h2>What will be lost</h2>
        <ul>
          {#each state.review.consequences as consequence, index (index)}
            <li><bdi>{consequence}</bdi></li>
          {/each}
        </ul>
      </div>
      <p class="expires">Expires <time datetime={state.review.expires_at}>{deadline(state.review.expires_at)}</time></p>
    {/if}
  {/if}
  <p role="status" class={{ warning: state.ready || state.canCheck }}>{state.message}</p>
  {#if state.ready}
    <footer>
      <Button variant="secondary" onclick={() => state.decide('cancel')}>Cancel deletion</Button>
      <Button variant="danger" onclick={() => state.decide('approve')}>Permanently delete {resource}</Button>
    </footer>
  {:else if state.canCheck}
    <footer><Button variant="secondary" onclick={state.check}>Check status</Button></footer>
  {/if}
</section>

<style>
  section {
    box-sizing: border-box;
    display: grid;
    gap: 1.25rem;
    width: min(100%, 38rem);
    padding: clamp(1rem, 5vw, 2rem);
    margin: auto;
    overflow-wrap: anywhere;
    --admin-danger-hover: color-mix(in srgb, var(--admin-danger) 85%, var(--admin-ink));
  }

  section.inset { padding: 1rem 0 0; margin: 0; }
  h1, h2, p, dl, dd, ul { margin: 0; }
  h1 { font-size: clamp(1.4rem, 5vw, 1.85rem); line-height: 1.2; letter-spacing: -.025em; }
  h2 { font-size: 1.0625rem; }
  header p, dt, .expires { color: var(--admin-muted); font-size: .875rem; }
  header p { margin-bottom: .5rem; font-weight: 600; }
  .identity {
    padding: 1rem;
    border-radius: var(--admin-radius-panel);
    background: var(--admin-soft);
    border: 1px solid var(--admin-border);
  }
  dl { display: grid; grid-template-columns: auto 1fr; gap: .375rem 1rem; margin-top: .75rem; font-size: .9375rem; }
  .identity bdi { white-space: pre-wrap; }
  code { font: .875rem var(--admin-mono); }
  ul { padding-inline-start: 1.25rem; }
  li { margin-top: .5rem; }
  li::marker { color: var(--admin-danger); }
  [role="status"] { padding: .875rem 1rem; border-radius: var(--admin-radius); background: var(--admin-soft); font-weight: 600; }
  [role="status"].warning { color: var(--admin-danger-text); background: var(--admin-danger-bg); }
  footer { display: flex; flex-wrap: wrap; gap: .75rem; justify-content: space-between; }
  footer :global(button) { white-space: normal; min-height: 44px; }
  @media (max-width: 29rem) {
    footer { flex-direction: column; }
  }
</style>
