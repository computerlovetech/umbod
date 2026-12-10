<script lang="ts">
  import { tick } from 'svelte';
  import { navigateToSignIn } from '#lib/admin/infrastructure/transport.js';
  import type { GitHubAppConnectionsState } from '#lib/admin/skill-sources/github-app-connections-state.svelte.js';
  import type { SkillSourceType } from '#lib/admin/skill-sources/domain/schemas.js';
  import type { SkillSourceRow, SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import AdminRecordList from '#lib/components/admin/shared/AdminRecordList.svelte';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import DelayedSpinner from '#lib/components/admin/shared/DelayedSpinner.svelte';
  import LoadingButton from '#lib/components/admin/shared/LoadingButton.svelte';
  import SetupProgress from '#lib/components/admin/shared/SetupProgress.svelte';
  import GitHubIcon from '#lib/components/shared/GitHubIcon.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import PlusIcon from '#lib/components/shared/PlusIcon.svelte';
  import PageContainer from '#lib/components/shared/workspace/PageContainer.svelte';
  import { useWorkspaceSession } from '#lib/workspace/workspace-session-context.js';
  import GitHubAppConnectionsDialog from './GitHubAppConnectionsDialog.svelte';
  import SkillSourceForm from './SkillSourceForm.svelte';
  import SkillSourceIdentity from './SkillSourceIdentity.svelte';
  import SkillSourceRevision from './SkillSourceRevision.svelte';
  import SkillSourceSetup from './SkillSourceSetup.svelte';
  import SkillSourceSyncPanel from './SkillSourceSyncPanel.svelte';

  let { state, connections }: { state: SkillSourcesState; connections: GitHubAppConnectionsState } = $props();
  const session = useWorkspaceSession();
  const dialogTitleId = $props.id();
  const pageTitleId = `${dialogTitleId}-page`;
  const connectionsButtonId = `${pageTitleId}-connections`;
  const deleteTitleId = `${dialogTitleId}-delete`;
  const deleteDescriptionId = `${deleteTitleId}-description`;
  const verifyDeleteId = `${deleteTitleId}-verify`;
  const steps = ['Provider', 'Configure', 'Review skills', 'Publish'];
  const providers = { github: { label: 'GitHub', Icon: GitHubIcon } } satisfies Record<SkillSourceType, { label: string; Icon: typeof GitHubIcon }>;

  async function chooseProvider(type: SkillSourceType): Promise<void> {
    state.chooseProvider(type);
    await focusEditorControl('[data-skill-source-name]');
  }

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

  function deleteButtonId(id: string): string {
    return `${deleteTitleId}-${id}`;
  }

  async function focusAfterDelete(preferredId: string): Promise<void> {
    await tick();
    const first = state.inventory.kind === 'ready' ? state.inventory.items[0] : undefined;
    const fallback = first && document.getElementById(deleteButtonId(first.id));
    const button = document.getElementById(deleteButtonId(preferredId)) ?? fallback;
    (button || document.getElementById(pageTitleId))?.focus({ preventScroll: true });
  }

  async function handleDeleteAction(id: string, action: () => void | Promise<void>): Promise<void> {
    await action();
    if (state.screen.kind === 'list') await focusAfterDelete(id);
    else if (state.screen.kind === 'delete' && state.screen.uncertain) {
      await tick();
      document.getElementById(verifyDeleteId)?.focus({ preventScroll: true });
    }
  }

  function editButtonId(id: string): string {
    return `${dialogTitleId}-edit-${id}`;
  }

  function syncButtonId(id: string): string {
    return `${dialogTitleId}-sync-${id}`;
  }

  async function focusAfterSync(id: string): Promise<void> {
    await tick();
    const target = document.getElementById(syncButtonId(id)) ?? document.getElementById(pageTitleId);
    target?.focus({ preventScroll: true });
  }

  async function closeSync(id: string): Promise<void> {
    if (!state.canDismiss) return;
    document.getElementById(dialogTitleId)?.closest('dialog')?.close();
    const back = state.back();
    await focusAfterSync(id);
    await back;
  }

  async function publishSync(id: string, mode: 'standard' | 'remove-all'): Promise<void> {
    if (await state.publishSync(mode)) await focusAfterSync(id);
  }

  async function closeConnections(): Promise<void> {
    connections.close();
    await tick();
    document.getElementById(connectionsButtonId)?.focus({ preventScroll: true });
  }

  async function closeEditor(): Promise<void> {
    if (!state.canDismiss) return;
    const screen = state.screen;
    const sourceId = screen.kind === 'form' && !screen.setup && screen.target.kind === 'edit' ? screen.target.id
      : screen.kind === 'missing' || screen.kind === 'read-failed' ? screen.id : undefined;
    document.getElementById(dialogTitleId)?.closest('dialog')?.close();
    const back = state.back();
    await tick();
    const opener = sourceId ? document.getElementById(editButtonId(sourceId)) : null;
    const fallback = document.activeElement === document.body ? document.getElementById(pageTitleId) : null;
    (opener ?? fallback)?.focus({ preventScroll: true });
    await back;
  }
</script>

<PageContainer>
  {#snippet identity()}
    <h1 id={pageTitleId} tabindex="-1" class="admin-title">Skill Sources</h1>
  {/snippet}
  {#snippet actions()}
    {#if !state.access}
      <Button id={connectionsButtonId} variant="secondary" onclick={connections.open}>GitHub App connections</Button>
    {/if}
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
    {#if state.notice}<p class="admin-message" role="status">{state.notice}</p>{/if}
    {@render inventory(true)}
  {/if}
</PageContainer>

{#if !state.access && connections.view.kind !== 'closed'}
  <GitHubAppConnectionsDialog state={connections} close={closeConnections} />
{/if}

{#if !state.access && state.screen.kind === 'delete'}
  {@const target = state.screen.target}
  {@const deleting = state.pending === 'delete'}
  {@const cancel = (): Promise<void> => handleDeleteAction(target.id, state.cancelDelete)}
  <ModalShell title="Delete skill source?" titleId={deleteTitleId} descriptionId={deleteDescriptionId} close={cancel} closeDisabled={deleting} role="alertdialog">
    <div class="modal-content">
      <div id={deleteDescriptionId} class="delete-description">
        <p><strong>{target.draft.name}</strong><br />{target.draft.repository_url}</p>
        <p>This permanently removes the source and any skills published from it. The GitHub repository is not affected.</p>
      </div>
      {#if state.screen.uncertain}
        <p class="admin-message admin-message-error" role="alert">Could not confirm deletion. Refresh the source list before trying again.</p>
      {/if}
      <div class="delete-actions">
        <Button variant="secondary" data-dialog-cancel disabled={deleting} onclick={cancel}>Cancel</Button>
        {#if state.screen.uncertain}
          <Button id={verifyDeleteId} onclick={() => handleDeleteAction(target.id, state.verifyDeletion)}>Refresh source list</Button>
        {:else}
          <LoadingButton variant="danger" label="Delete source" loadingLabel="Deleting source" loading={deleting} onclick={() => handleDeleteAction(target.id, state.confirmDelete)} />
        {/if}
      </div>
    </div>
  </ModalShell>
{:else if !state.access && state.screen.kind === 'sync'}
  {@const source = state.screen.source}
  {@const close = (): Promise<void> => closeSync(source.id)}
  {@const publish = (mode: 'standard' | 'remove-all'): Promise<void> => publishSync(source.id, mode)}
  <ModalShell title="Review snapshot" titleId={dialogTitleId} {close} closeLabel="Close snapshot review" closeDisabled={!state.canDismiss} initialFocus="[data-dialog-title]">
    <div class="modal-content">
      <SkillSourceSyncPanel name={source.draft.name} sync={state.sync} {close} {publish} />
    </div>
  </ModalShell>
{:else if !state.access && state.screen.kind !== 'list'}
  <ModalShell
    title={state.screen.kind === 'provider' || state.screen.kind === 'setup' || (state.screen.kind === 'form' && state.screen.setup) ? 'New skill source' : 'Edit skill source'}
    titleId={dialogTitleId}
    close={closeEditor}
    closeDisabled={!state.canDismiss}
    initialFocus="[data-skill-source-provider], [data-skill-source-name]"
  >
    <div class="modal-content">
      {#if state.screen.kind === 'provider'}
        <section aria-labelledby={`${dialogTitleId}-provider`}>
          <SetupProgress {steps} current={1} />
          <h3 id={`${dialogTitleId}-provider`}>Choose a provider</h3>
          <div class="provider-options">
            {#each state.providers as type (type)}
              {@const { label, Icon } = providers[type]}
              <Button variant="secondary" class="provider-card" data-skill-source-provider onclick={() => chooseProvider(type)}>
                <span class="provider-icon"><Icon /></span>
                {label}
              </Button>
            {/each}
          </div>
        </section>
      {:else if state.screen.kind === 'opening'}
        <DelayedSpinner active={true} label="Loading skill source" inline />
      {:else if state.screen.kind === 'missing'}
        <p class="admin-message admin-message-error" role="alert">This skill source no longer exists.</p>
      {:else if state.screen.kind === 'read-failed'}
        <p class="admin-message admin-message-error" role="alert">Could not load this skill source.</p>
        <Button variant="secondary" onclick={retryOpen}>Retry</Button>
      {:else if state.screen.kind === 'form'}
        <div>
          {#if state.screen.setup}
            <SetupProgress {steps} current={2} />
            <h3 tabindex="-1" data-skill-source-step>Configure source</h3>
          {/if}
          <SkillSourceForm form={state.screen} {state} {connections} {dialogTitleId} close={closeEditor} {focusStep} />
        </div>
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
          <SetupProgress {steps} current={state.screen.step === 'review' ? 3 : 4} />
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
      <AdminRecordList --record-actions-width="8.25rem" items={state.inventory.items} keyOf={(item: SkillSourceRow): string => item.id} label="Skill sources" recordHeading="Source" detailHeading="Configuration" emptyMessage="No skill sources configured.">
        {#snippet identity(item: SkillSourceRow)}
          <SkillSourceIdentity name={item.draft.name} reference={item.draft.repository_url} />
        {/snippet}
        {#snippet detail(item: SkillSourceRow)}
          <SkillSourceRevision revision={item.revision} />
        {/snippet}
        {#snippet actions(item: SkillSourceRow)}
          <Button id={editButtonId(item.id)} variant="secondary" iconOnly aria-label={`Edit ${item.draft.name}`} tooltip="Edit skill source" aria-haspopup="dialog" onclick={() => state.open(item.id)}>
            <svg aria-hidden="true" focusable="false" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m15 4 5 5M4 20l5-1L21 7a2.1 2.1 0 0 0-5-5L4 14zM4 20h16" /></svg>
          </Button>
          <Button id={syncButtonId(item.id)} variant="secondary" iconOnly aria-label={`Preview sync for ${item.draft.name}`} tooltip="Preview sync" aria-haspopup="dialog" onclick={() => state.openSync(item.id)}>
            <svg aria-hidden="true" focusable="false" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20 5v5h-5M4 19v-5h5M4.6 9a8 8 0 0 1 13.2-3L20 10M4 14l2.2 4a8 8 0 0 0 13.2-3" /></svg>
          </Button>
          <Button id={deleteButtonId(item.id)} variant="danger" iconOnly aria-label={`Delete ${item.draft.name}`} tooltip="Delete skill source" onclick={() => state.requestDelete(item.id)}>
            <svg aria-hidden="true" focusable="false" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M9 6V4h6v2M5 6l1 14h12l1-14M10 10v6M14 10v6" /></svg>
          </Button>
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
  .delete-description { overflow-wrap: anywhere; }
  .delete-description p { margin: 0; }
  .delete-description p + p { margin-top: .75rem; }
  .delete-actions { display: flex; flex-wrap: wrap; gap: .75rem; justify-content: flex-end; }
  .modal-content { display: grid; gap: 1.25rem; min-height: 0; overflow-y: auto; padding: 1rem .25rem .25rem; scroll-padding: .25rem; }
  h3 { font-size: 1.125rem; margin: 0 0 .75rem; }
  .provider-options { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); gap: .625rem; }
  .provider-options :global(.provider-card) { justify-content: flex-start; gap: .75rem; min-height: 3.75rem; padding: .75rem; border-radius: var(--admin-radius-panel); border-color: var(--admin-border-strong); background: var(--admin-soft); }
  .provider-options :global(.provider-card:hover) { background: var(--admin-accent-soft); border-color: var(--admin-accent); }
  .provider-icon { font-size: 1.5rem; }
  .metadata { color: var(--admin-muted); font-size: .85rem; overflow-wrap: anywhere; }
  .verification { margin-top: 1.5rem; }
  .verification h2 { font-size: 1rem; }
  .verification-list { padding-inline-start: 1.25rem; }
  .saved-fields { display: grid; gap: .375rem; font-size: .85rem; overflow-wrap: anywhere; }
  .saved-fields div { display: flex; flex-wrap: wrap; gap: .25rem .75rem; }
  .saved-fields dt { font-weight: 600; }
  .saved-fields dd { margin: 0; }
</style>
