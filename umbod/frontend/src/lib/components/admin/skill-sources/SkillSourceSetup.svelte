<script lang="ts">
  import type { SkillSourceSyncState } from '#lib/admin/skill-sources/skill-source-sync-state.svelte.js';
  import type { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import SkillSourceDiff from './SkillSourceDiff.svelte';
  import SkillSourceSyncFeedback from './SkillSourceSyncFeedback.svelte';

  let { setup, state, close, focusStep }: {
    setup: Extract<SkillSourcesState['screen'], { kind: 'setup' }>;
    state: SkillSourcesState;
    close: () => void;
    focusStep: () => Promise<void>;
  } = $props();
  const warningId = $props.id();

  async function configure(): Promise<void> {
    await state.configureSetup();
    await focusStep();
  }

  async function review(): Promise<void> {
    state.reviewSetup();
    await focusStep();
  }

  async function confirm(): Promise<void> {
    state.confirmSetup();
    await focusStep();
  }

  function retryPreview(): void {
    void state.sync.preparePreview();
    void focusStep();
  }

  function checkStatus(): void {
    void state.sync.checkStatus();
    void focusStep();
  }

  async function publish(): Promise<void> {
    await state.publishSetup();
    await focusStep();
  }
</script>

{@render content(state.sync.view)}

{#snippet content(view: SkillSourceSyncState['view'])}
  {#if setup.step === 'review'}
    <h3 tabindex="-1" data-skill-source-step>Review skills</h3>
    <SkillSourceSyncFeedback {view} />
    {#if view.candidate}
      <p role="status">{view.candidate.skill_count === 0 ? 'No skills were found in this source.' : `${view.candidate.skill_count} ${view.candidate.skill_count === 1 ? 'skill' : 'skills'} found.`}</p>
      <SkillSourceDiff diff={view.candidate.diff} />
    {:else if view.pending}
      <DelayedSpinner active={true} label="Preparing skill preview" inline />
    {:else if !view.uncertain && !view.configurationChanged && view.issue !== 'source_not_found'}
      {#if view.status?.published.kind === 'published'}
        <p>Published snapshot · {view.status.published.skill_count} {view.status.published.skill_count === 1 ? 'skill' : 'skills'} · <code>{view.status.published.commit_id}</code></p>
      {/if}
      <Button variant="secondary" onclick={retryPreview}>{view.issue ? 'Retry preview' : 'Preview skills'}</Button>
    {/if}
    {#if view.uncertain}
      <LoadingButton variant="secondary" loading={view.pending === 'status'} label="Check status" loadingLabel="Checking status" onclick={checkStatus} />
    {/if}
    <div class="actions">
      {#if state.canEdit && !view.uncertain && view.issue !== 'source_not_found'}
        <Button variant="secondary" onclick={configure}>Back</Button>
      {/if}
      <div class="end">
        <Button variant="secondary" onclick={close}>{view.uncertain || view.status?.published.kind === 'published' || view.issue === 'source_not_found' ? 'Close' : 'Finish without publishing'}</Button>
        {#if view.canPublish}
          <Button onclick={confirm}>Continue to publish</Button>
        {/if}
      </div>
    </div>
  {:else if setup.step === 'publish'}
    <h3 tabindex="-1" data-skill-source-step>Publish snapshot</h3>
    <SkillSourceSyncFeedback {view} />
    {#if view.candidate}
      <dl>
        <dt>Source</dt><dd>{setup.source.draft.name}</dd>
        <dt>Git ref</dt><dd>{setup.source.draft.ref}</dd>
        <dt>Commit</dt><dd><code>{view.candidate.commit_id}</code></dd>
      </dl>
      <SkillSourceDiff diff={view.candidate.diff} summaryOnly />
    {/if}
    {#if view.removesAll}
      <p id={warningId} class="admin-message admin-message-error">Publishing this snapshot will remove all previously published skills from this source.</p>
    {/if}
    <div class="actions">
      <Button variant="secondary" disabled={view.pending === 'publish'} onclick={review}>Back</Button>
      <div class="end">
        <Button variant="secondary" disabled={!state.canDismiss} onclick={close}>{view.uncertain ? 'Close' : 'Finish without publishing'}</Button>
        {#if view.candidate}
          <LoadingButton variant={view.removesAll ? 'danger' : 'primary'} loading={view.pending === 'publish'} disabled={!view.canPublish} label={view.removesAll ? 'Publish and remove all previous skills' : 'Publish snapshot'} loadingLabel="Publishing" aria-describedby={view.removesAll ? warningId : undefined} onclick={publish} />
        {/if}
      </div>
    </div>
  {:else}
    <h3 tabindex="-1" data-skill-source-step>Snapshot published</h3>
    <p>The reviewed snapshot is now published for {setup.source.draft.name}.</p>
    <div class="actions"><div class="end"><Button onclick={close}>Done</Button></div></div>
  {/if}
{/snippet}

<style>
  h3 { font-size: 1.125rem; margin: 0 0 .75rem; }
  p, dl { margin-block: .75rem; }
  dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: .25rem .75rem; }
  dt { color: var(--admin-muted); }
  dd { margin: 0; overflow-wrap: anywhere; }
  code { overflow-wrap: anywhere; }
  .actions, .end { display: flex; flex-wrap: wrap; gap: .75rem; }
  .actions { margin-top: 1rem; }
  .end { margin-inline-start: auto; justify-content: flex-end; }
</style>
