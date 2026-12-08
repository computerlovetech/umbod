<script lang="ts">
  import type { SkillSourceSyncState } from '#lib/admin/skill-sources/skill-source-sync-state.svelte.js';
  import LoadingButton from '#lib/components/admin/shared/LoadingButton.svelte';
  import DateTimeView from '#lib/components/shared/DateTimeView.svelte';

  let { sync }: { sync: SkillSourceSyncState } = $props();
  const id = $props.id();

  const messages: Readonly<Record<NonNullable<SkillSourceSyncState['view']['issue']>, string>> = {
    source_not_found: 'This skill source no longer exists.',
    stale_preview: 'The configuration or publication changed. Check status and create a new preview.',
    candidate_not_pending: 'This preview is no longer available. Check status and create a new preview.',
    storage_unavailable: 'Skill source storage is unavailable. Try again later.',
    source_unavailable: 'The GitHub repository could not be reached. Check the configuration or try again.',
    access_denied: 'GitHub denied access to this repository. Check that the repository is public.',
    unsupported_access: 'This source does not support public GitHub sync.',
    source_limit_exceeded: 'The repository or skill directory exceeds the sync limits.',
    ref_not_found: 'The saved Git ref was not found.',
    directory_not_found: 'The saved directory was not found at this Git ref.',
    invalid_skill: 'At least one skill in the saved directory is invalid.',
    duplicate_skill_name: 'The saved directory contains duplicate skill names.',
    upstream_rate_limited: 'GitHub is rate limiting requests. Wait and try again.',
    upstream_timed_out: 'GitHub took too long to respond. Try again.',
    unavailable: 'The sync service could not complete the request.'
  };
</script>

<section class="admin-panel sync-panel" aria-labelledby={`${id}-heading`}>
  <h2 id={`${id}-heading`}>Manual sync</h2>

  <div aria-live="polite">
    {#if sync.view.status}
      {#if sync.view.status.published.kind === 'unpublished'}
        <p>{sync.view.lastConfirmed ? 'Last confirmed status: unpublished.' : 'No snapshot has been published.'}</p>
      {:else}
        {@const published = sync.view.status.published}
        <p>{sync.view.lastConfirmed ? 'Last confirmed publication' : 'Published snapshot'} · Revision {published.configuration_version} · {published.skill_count} {published.skill_count === 1 ? 'skill' : 'skills'}</p>
        <p class="commit">Commit <code>{published.commit_id}</code></p>
        {#if published.configuration_version !== sync.view.status.configuration_version}
          <p>The published snapshot is from a previous configuration revision.</p>
        {/if}
      {/if}
    {/if}
  </div>

  {#if sync.view.configurationChanged}
    <p class="admin-message admin-message-error" role="alert">The saved configuration changed. Reload the latest configuration before checking GitHub.</p>
  {/if}
  {#if sync.view.uncertain}
    <p class="admin-message admin-message-error" role="alert">Publication could not be confirmed. Check status before continuing.</p>
  {/if}
  {#if sync.view.issue}
    <p class="admin-message admin-message-error" role="alert">{messages[sync.view.issue]}</p>
  {/if}

  <div class="actions">
    <LoadingButton variant="secondary" loading={sync.view.pending === 'status'} disabled={sync.view.pending !== null} label="Check status" loadingLabel="Checking status" onclick={sync.checkStatus} />
    {#if sync.view.previewAvailable}
      <LoadingButton variant="secondary" loading={sync.view.pending === 'preview'} disabled={!sync.view.canPreview} label="Preview sync" loadingLabel="Checking GitHub" onclick={sync.preview} />
    {/if}
  </div>

  {#if sync.view.candidate}
    {@const candidate = sync.view.candidate}
    <section class="preview" aria-labelledby={`${id}-preview`}>
      <h3 id={`${id}-preview`}>{sync.view.issue ? 'Previous preview' : 'Preview'} · Revision {candidate.configuration_version}</h3>
      <p class="commit">Commit <code>{candidate.commit_id}</code></p>
      <p>Checked <DateTimeView value={candidate.checked_at} /></p>
      {#if candidate.skill_count === 0}
        <p>No skills were found in this source.</p>
      {:else}
        <p>{candidate.skill_count} {candidate.skill_count === 1 ? 'skill' : 'skills'} found.</p>
      {/if}
      <div class="diff">
        {@render group('Added', candidate.diff.added)}
        {@render group('Changed', candidate.diff.changed)}
        {@render group('Removed', candidate.diff.removed)}
      </div>
      {#if sync.view.removesAll}
        <p class="admin-message admin-message-error" id={`${id}-remove`}>Publishing this snapshot will remove all previously published skills from this source.</p>
        <LoadingButton variant="danger" loading={sync.view.pending === 'publish'} disabled={!sync.view.canPublish} label={candidate.skill_count === 0 ? 'Publish and remove all skills' : 'Publish and remove all previous skills'} loadingLabel="Publishing" aria-describedby={`${id}-remove`} onclick={sync.publishRemoval} />
      {:else}
        <LoadingButton loading={sync.view.pending === 'publish'} disabled={!sync.view.canPublish} label="Publish snapshot" loadingLabel="Publishing" onclick={sync.publish} />
      {/if}
    </section>
  {/if}
</section>

{#snippet group(label: string, names: readonly string[])}
  <div>
    <h4>{label} ({names.length})</h4>
    {#if names.length}
      <ul>
        {#each names as name (name)}
          <li>{name}</li>
        {/each}
      </ul>
    {/if}
  </div>
{/snippet}

<style>
  .sync-panel { min-width: 0; max-width: 42rem; }
  h2 { font-size: 1.175rem; margin: 0; }
  h3 { font-size: 1rem; margin: 0; }
  h4 { font-size: .875rem; margin: 0; }
  p { margin-block: .5rem; }
  .commit, li { overflow-wrap: anywhere; }
  .actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: 1rem; }
  .preview { margin-top: 1rem; border-top: 1px solid var(--admin-border); padding-top: 1rem; }
  .diff { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 7rem), 1fr)); gap: .75rem; margin-block: .75rem; }
  ul { margin-block: .25rem 0; padding-inline-start: 1.25rem; }
</style>
