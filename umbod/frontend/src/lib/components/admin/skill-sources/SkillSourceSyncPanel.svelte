<script lang="ts">
  import type { SkillSourceSyncState } from '#lib/admin/skill-sources/skill-source-sync-state.svelte.js';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import DateTimeView from '#lib/components/shared/DateTimeView.svelte';
  import SkillSourceDiff from './SkillSourceDiff.svelte';
  import SkillSourceSyncFeedback from './SkillSourceSyncFeedback.svelte';

  let { name, sync, close, publish }: {
    name: string;
    sync: Pick<SkillSourceSyncState, 'view' | 'preview' | 'checkStatus'>;
    close: () => Promise<void>;
    publish: (mode: 'standard' | 'remove-all') => Promise<void>;
  } = $props();
  const id = $props.id();
</script>

<p class="source-name">{name}</p>

{#if sync.view.status}
  {@const { published } = sync.view.status}
  <section class="snapshot" aria-labelledby={`${id}-published`} aria-live="polite">
    <h3 id={`${id}-published`}>{sync.view.lastConfirmed ? 'Last confirmed publication' : 'Published snapshot'}</h3>
    {#if published.kind === 'unpublished'}
      <p>No snapshot has been published.</p>
    {:else}
      <p>Revision {published.publication_version} · {published.skill_count} {published.skill_count === 1 ? 'skill' : 'skills'}</p>
      <p class="commit">Commit <code>{published.commit_id}</code></p>
      {#if published.configuration_version !== sync.view.status.configuration_version}
        <p>Published from a previous configuration revision.</p>
      {/if}
    {/if}
  </section>
{/if}

<SkillSourceSyncFeedback view={sync.view} />

{#if sync.view.pending === 'status' || sync.view.pending === 'preview'}
  <DelayedSpinner active={true} inline label={sync.view.pending === 'status' ? 'Checking publication status' : 'Preparing snapshot preview'} />
{/if}

{#if sync.view.candidate}
  {@const candidate = sync.view.candidate}
  <section class="snapshot preview" aria-labelledby={`${id}-preview`}>
    <h3 id={`${id}-preview`}>{sync.view.issue ? 'Previous preview' : 'Incoming snapshot'}</h3>
    <p>{candidate.skill_count} {candidate.skill_count === 1 ? 'skill' : 'skills'} found · Checked <DateTimeView value={candidate.checked_at} /></p>
    <p class="commit">Commit <code>{candidate.commit_id}</code></p>
    {#if sync.view.unchanged}
      <p role="status">No changes since the published snapshot.</p>
    {:else}
      <SkillSourceDiff diff={candidate.diff} />
    {/if}
    {#if sync.view.removesAll}
      <p class="admin-message admin-message-error" id={`${id}-remove`}>Publishing this snapshot will remove all previously published skills from this source.</p>
    {/if}
  </section>
{/if}

<div class="actions">
  <Button variant="secondary" disabled={sync.view.pending === 'publish'} onclick={close}>{sync.view.configurationChanged ? 'Close and refresh sources' : 'Close'}</Button>
  {#if sync.view.candidate && !sync.view.unchanged}
    {#if sync.view.removesAll}
      <LoadingButton variant="danger" loading={sync.view.pending === 'publish'} disabled={!sync.view.canPublish} label={sync.view.candidate.skill_count === 0 ? 'Publish and remove all skills' : 'Publish and remove all previous skills'} loadingLabel="Publishing" aria-describedby={`${id}-remove`} onclick={() => publish('remove-all')} />
    {:else}
      <LoadingButton loading={sync.view.pending === 'publish'} disabled={!sync.view.canPublish} label="Publish snapshot" loadingLabel="Publishing" onclick={() => publish('standard')} />
    {/if}
  {:else if sync.view.pending === null && !sync.view.configurationChanged && sync.view.issue !== 'source_not_found' && !sync.view.unchanged}
    {#if sync.view.previewAvailable}
      <Button onclick={sync.preview}>{sync.view.issue ? 'Retry preview' : 'Preview sync'}</Button>
    {:else}
      <Button onclick={sync.checkStatus}>Check status</Button>
    {/if}
  {/if}
</div>

<style>
  .source-name { font-weight: 600; overflow-wrap: anywhere; }
  .snapshot { background: var(--admin-soft); border: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel); min-width: 0; padding: 1rem; }
  .preview { background: var(--admin-panel); }
  h3 { font-size: 1rem; margin: 0; }
  p { margin: 0; }
  .snapshot p { margin-top: .5rem; }
  .commit { overflow-wrap: anywhere; }
  .actions { display: flex; flex-wrap: wrap; gap: .75rem; justify-content: flex-end; }
</style>
