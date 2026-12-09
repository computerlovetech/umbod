<script lang="ts">
  import { tick } from 'svelte';
  import { navigateToSignIn } from '#lib/admin/infrastructure/transport.js';
  import type { SkillSourceType } from '#lib/admin/skill-sources/domain/schemas.js';
  import type { SkillSourceRow, SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import AdminRecordList from '#lib/components/admin/shared/AdminRecordList.svelte';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import DelayedSpinner from '#lib/components/admin/shared/DelayedSpinner.svelte';
  import SetupProgress from '#lib/components/admin/shared/SetupProgress.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import PlusIcon from '#lib/components/shared/PlusIcon.svelte';
  import PageContainer from '#lib/components/shared/workspace/PageContainer.svelte';
  import { useWorkspaceSession } from '#lib/workspace/workspace-session-context.js';
  import SkillSourceForm from './SkillSourceForm.svelte';
  import SkillSourceSetup from './SkillSourceSetup.svelte';
  import SkillSourceSyncPanel from './SkillSourceSyncPanel.svelte';

  let { state }: { state: SkillSourcesState } = $props();
  const session = useWorkspaceSession();
  const dialogTitleId = $props.id();
  const pageTitleId = `${dialogTitleId}-page`;
  const steps = ['Configure', 'Review skills', 'Publish'];
  const providerLabels: Readonly<Record<SkillSourceType, string>> = { github: 'GitHub' };

  async function focusEditorControl(selector: string): Promise<void> {
    await tick();
    const dialog = document.getElementById(dialogTitleId)?.closest('dialog[open]');
    dialog?.querySelector<HTMLElement>(selector)?.focus();
  }

  function focusStep(): Promise<void> {
    return focusEditorControl('[data-skill-source-step]');
  }

  function retryOpen(): void {
    document.getElementById(dialogTitleId)?.focus();
    void state.retryOpen();
  }

  async function closeEditor(): Promise<void> {
    if (!state.canDismiss) return;
    document.getElementById(dialogTitleId)?.closest('dialog')?.close();
    const back = state.back();
    await tick();
    if (document.activeElement === document.body) {
      document.getElementById(pageTitleId)?.focus({ preventScroll: true });
    }
    await back;
  }
</script>

<PageContainer>
  {#snippet identity()}
    <h1 id={pageTitleId} tabindex="-1" class="admin-title">Skill Sources</h1>
  {/snippet}
  {#snippet actions()}
    {#if state.canCreate}
      <Button onclick={state.create}><PlusIcon />New skill source</Button>
    {/if}
  {/snippet}

  {#if state.access}
    {@const recovery = session.presentation().accountRecovery}
    <p class="admin-message admin-message-error" role="alert">
      {#if recovery.kind === 'unavailable'}
        {recovery.pageMessage}
      {:else if state.access === 'signin'}
        Your sign-in was not accepted by the API. Sign in again or contact your administrator.
      {:else}
        You do not have permission to access this administration area. Contact your administrator.
      {/if}
    </p>
    {#if state.access === 'signin' && recovery.kind === 'sign-in'}
      <Button onclick={navigateToSignIn}>Sign in again</Button>
    {/if}
  {:else}
    {@render inventory(true)}
  {/if}
</PageContainer>

{#if !state.access && state.screen.kind !== 'list'}
  <ModalShell
    title={state.screen.kind === 'setup' || (state.screen.kind === 'form' && state.screen.setup) ? 'New skill source' : 'Edit skill source'}
    titleId={dialogTitleId}
    close={closeEditor}
    closeDisabled={!state.canDismiss}
    initialFocus="[data-skill-source-name]"
  >
    <div class="modal-content">
      {#if state.screen.kind === 'opening'}
        <DelayedSpinner active={true} label="Loading skill source" inline />
      {:else if state.screen.kind === 'missing'}
        <p class="admin-message admin-message-error" role="alert">This skill source no longer exists.</p>
      {:else if state.screen.kind === 'read-failed'}
        <p class="admin-message admin-message-error" role="alert">Could not load this skill source.</p>
        <Button variant="secondary" onclick={retryOpen}>Retry</Button>
      {:else if state.screen.kind === 'form'}
        <div>
          {#if state.screen.setup}
            <SetupProgress {steps} current={1} />
            <h3 tabindex="-1" data-skill-source-step>Configure source</h3>
          {/if}
          <SkillSourceForm form={state.screen} {state} {dialogTitleId} close={closeEditor} {focusStep} />
        </div>
        {#if state.sync.view.active}
          <SkillSourceSyncPanel sync={state.sync} />
        {/if}
        {#if state.screen.verifyList}
          <section class="verification" aria-labelledby={`${dialogTitleId}-verification`}>
            <h2 id={`${dialogTitleId}-verification`}>Saved skill sources</h2>
            {@render inventory(false)}
          </section>
        {:else if state.screen.feedback.kind === 'uncertain' && state.screen.feedback.checked}
          <section class="verification" aria-labelledby={`${dialogTitleId}-verification`}>
            <h2 id={`${dialogTitleId}-verification`}>Saved configuration</h2>
            {@render savedConfiguration(state.screen.feedback.checked)}
            <Button variant="secondary" disabled={state.pending !== null} onclick={state.useChecked}>Use saved configuration</Button>
          </section>
        {/if}
      {:else if state.screen.kind === 'setup'}
        <div>
          <SetupProgress {steps} current={state.screen.step === 'review' ? 2 : 3} />
          <SkillSourceSetup setup={state.screen} {state} close={closeEditor} {focusStep} />
        </div>
      {/if}
    </div>
  </ModalShell>
{/if}

{#snippet inventory(editable: boolean)}
  {#if state.inventory.kind === 'loading'}
    <DelayedSpinner active={true} label="Loading skill sources" inline />
  {:else if state.inventory.kind === 'failed'}
    <p class="admin-message admin-message-error" role="alert">Could not load skill sources.</p>
    {#if editable}<Button variant="secondary" onclick={state.refreshList}>Retry</Button>{/if}
  {:else if state.inventory.kind === 'ready'}
    {#if editable}
      <AdminRecordList items={state.inventory.items} keyOf={(item: SkillSourceRow): string => item.id} label="Skill sources" recordHeading="Source" detailHeading="Configuration" emptyMessage="No skill sources configured.">
        {#snippet identity(item: SkillSourceRow)}
          <strong>{item.draft.name}</strong>
          <div class="metadata">{item.draft.repository_url}</div>
        {/snippet}
        {#snippet detail(item: SkillSourceRow)}
          <div class="metadata">{providerLabels[item.type]} · Revision {item.revision}</div>
        {/snippet}
        {#snippet actions(item: SkillSourceRow)}
          <Button variant="secondary" size="compact" aria-label={`Edit ${item.draft.name}`} onclick={() => state.open(item.id)}>Edit</Button>
        {/snippet}
      </AdminRecordList>
    {:else}
      <ul class="verification-list">
        {#each state.inventory.items as item (item.id)}
          <li>{@render savedConfiguration(item)}</li>
        {:else}
          <li>No skill sources configured.</li>
        {/each}
      </ul>
    {/if}
  {/if}
{/snippet}

{#snippet savedConfiguration(item: SkillSourceRow)}
  <strong>{item.draft.name}</strong>
  <div class="metadata">{item.draft.repository_url} · Revision {item.revision}</div>
  <dl class="saved-fields">
    <div><dt>Git ref</dt><dd>{item.draft.ref}</dd></div>
    <div><dt>Directory</dt><dd>{item.draft.directory}</dd></div>
    <div><dt>Access</dt><dd>{item.draft.access === 'github_app' ? 'GitHub App' : 'Public'}</dd></div>
    {#if item.draft.access === 'github_app'}
      <div><dt>Connection ID</dt><dd>{item.draft.connection_id}</dd></div>
    {/if}
  </dl>
{/snippet}

<style>
  .modal-content { display: grid; gap: 1.25rem; min-height: 0; overflow-y: auto; padding: 1rem .25rem .25rem; scroll-padding: .25rem; }
  h3 { font-size: 1.125rem; margin: 0 0 .75rem; }
  .metadata { color: var(--admin-muted); font-size: .85rem; overflow-wrap: anywhere; }
  .verification { margin-top: 1.5rem; }
  .verification h2 { font-size: 1rem; }
  .verification-list { padding-inline-start: 1.25rem; }
  .saved-fields { display: grid; gap: .375rem; font-size: .85rem; overflow-wrap: anywhere; }
  .saved-fields div { display: flex; flex-wrap: wrap; gap: .25rem .75rem; }
  .saved-fields dt { font-weight: 600; }
  .saved-fields dd { margin: 0; }
</style>
