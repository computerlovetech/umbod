<script lang="ts">
  import type { SkillSourceSyncState } from '#lib/admin/skill-sources/skill-source-sync-state.svelte.js';
  import LoadingButton from '#lib/components/admin/shared/LoadingButton.svelte';
  import DateTimeView from '#lib/components/shared/DateTimeView.svelte';
  import SkillSourceDiff from './SkillSourceDiff.svelte';
  import SkillSourceSyncFeedback from './SkillSourceSyncFeedback.svelte';

  let { sync }: { sync: SkillSourceSyncState } = $props();
  const id = $props.id();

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

  <SkillSourceSyncFeedback view={sync.view} />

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
      <SkillSourceDiff diff={candidate.diff} />
      {#if sync.view.removesAll}
        <p class="admin-message admin-message-error" id={`${id}-remove`}>Publishing this snapshot will remove all previously published skills from this source.</p>
        <LoadingButton variant="danger" loading={sync.view.pending === 'publish'} disabled={!sync.view.canPublish} label={candidate.skill_count === 0 ? 'Publish and remove all skills' : 'Publish and remove all previous skills'} loadingLabel="Publishing" aria-describedby={`${id}-remove`} onclick={sync.publishRemoval} />
      {:else}
        <LoadingButton loading={sync.view.pending === 'publish'} disabled={!sync.view.canPublish} label="Publish snapshot" loadingLabel="Publishing" onclick={sync.publish} />
      {/if}
    </section>
  {/if}
</section>

<style>
  .sync-panel { min-width: 0; max-width: 42rem; }
  h2 { font-size: 1.175rem; margin: 0; }
  h3 { font-size: 1rem; margin: 0; }
  p { margin-block: .5rem; }
  .commit { overflow-wrap: anywhere; }
  .actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: 1rem; }
  .preview { margin-top: 1rem; border-top: 1px solid var(--admin-border); padding-top: 1rem; }
</style>
