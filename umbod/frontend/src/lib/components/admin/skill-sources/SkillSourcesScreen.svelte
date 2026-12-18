<script lang="ts">
  import { tick } from 'svelte';
  import type { Attachment } from 'svelte/attachments';
  import { navigateToSignIn } from '#lib/admin/infrastructure/transport.js';
  import type { GitHubAppConnectionsState } from '#lib/admin/skill-sources/github-app-connections-state.svelte.js';
  import { gitHubRepositoryUrlSchema } from '#lib/admin/skill-sources/domain/schemas.js';
  import type { SkillSourceAccess } from '#lib/admin/skill-sources/skill-source-state-model.js';
  import type { InventoryRow, SkillSourceRow, SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import AdminRecordList from '#lib/components/admin/shared/AdminRecordList.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DelayedSpinner from '#lib/components/primitives/loading/DelayedSpinner.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import SetupProgress from '#lib/components/admin/shared/SetupProgress.svelte';
  import { openNativeDialog } from '#lib/components/shared/dialogs/native-dialog.js';
  import GitHubIcon from '#lib/components/shared/GitHubIcon.svelte';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import PlusIcon from '#lib/components/shared/PlusIcon.svelte';
  import PageContainer from '#lib/components/shared/workspace/PageContainer.svelte';
  import { useWorkspaceSession } from '#lib/workspace/workspace-session-context.js';
  import GitHubAppConnectionsPanel from './GitHubAppConnectionsPanel.svelte';
  import SkillSourceForm from './SkillSourceForm.svelte';
  import SkillSourceIdentity from './SkillSourceIdentity.svelte';
  import SkillSourceRevision from './SkillSourceRevision.svelte';
  import SkillSourceSetup from './SkillSourceSetup.svelte';
  import SkillSourceSyncPanel from './SkillSourceSyncPanel.svelte';

  let { state, connections }: { state: SkillSourcesState; connections: GitHubAppConnectionsState } = $props();
  const session = useWorkspaceSession();
  const dialogTitleId = $props.id();
  const pageTitleId = `${dialogTitleId}-page`;
  const newSourceButtonId = `${dialogTitleId}-new`;
  const deleteTitleId = `${dialogTitleId}-delete`;
  const deleteDescriptionId = `${deleteTitleId}-description`;
  const verifyDeleteId = `${deleteTitleId}-verify`;
  const setupSteps = ['Configure source', 'Review skills', 'Publish'];
  const publicSteps = ['Source type', ...setupSteps];
  const appSteps = ['Source type', 'Connect GitHub App', ...setupSteps];
  const sourceChoices = [
    { access: 'public', label: 'GitHub Public', description: 'Public repository; no credentials needed.' },
    { access: 'github_app', label: 'GitHub App', description: 'Use an installed GitHub App to access a repository, including private repositories.' }
  ] as const;

  async function chooseSource(access: SkillSourceAccess): Promise<void> {
    state.chooseSource(access);
    if (state.screen.kind === 'connection') {
      connections.open();
      await focusStep();
    } else await focusEditorControl('[data-skill-source-name]');
  }

  async function backInSetup(): Promise<void> {
    const previous = state.screen;
    state.backSetup();
    if (state.screen.kind === 'connection') {
      connections.open();
      await focusStep();
    } else if (state.screen.kind === 'source') {
      connections.close();
      const access = previous.kind === 'connection' ? 'github_app' : 'public';
      await focusEditorControl(`[data-skill-source-choice="${access}"]`);
    }
  }

  async function configureConnection(): Promise<void> {
    const screen = state.screen;
    if (screen.kind !== 'connection') return;
    state.configureConnection(connections.connection(screen.form.draft.connection_id));
    connections.close();
    await focusEditorControl('[data-skill-source-name]');
  }

  function changeAccess(access: string): void {
    state.changeAccess(access);
    if (access === 'public') connections.close();
  }

  async function manageConnections(): Promise<void> {
    connections.open();
    await focusStep();
  }

  async function backToEditor(): Promise<void> {
    connections.close();
    await focusEditorControl('[data-manage-skill-source-connections]');
  }

  async function completeConnectionEdit(): Promise<void> {
    connections.finishEditing();
    await focusEditorControl('[data-manage-skill-source-connections]');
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
    const first = state.inventory.kind === 'ready' ? state.inventory.items.find((item) => item.type === 'github') : undefined;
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

  const attachEditorDialog: Attachment<HTMLDialogElement> = (dialog) => {
    const cancel = (event: Event): void => {
      event.preventDefault();
      void closeEditor();
    };
    dialog.addEventListener('cancel', cancel);
    openNativeDialog(dialog, '[data-skill-source-choice], [data-skill-source-name]');
    return () => {
      dialog.removeEventListener('cancel', cancel);
      if (dialog.open) dialog.close();
    };
  };

  async function closeEditor(): Promise<void> {
    if (!state.canDismiss || connections.pending) return;
    if (connections.view.kind === 'create' || connections.view.kind === 'rotate') {
      connections.back();
      await focusStep();
      return;
    }
    connections.close();
    const screen = state.screen;
    const sourceId = screen.kind === 'form' && !screen.setup && screen.target.kind === 'edit' ? screen.target.id
      : screen.kind === 'missing' || screen.kind === 'read-failed' ? screen.id : undefined;
    document.getElementById(dialogTitleId)?.closest('dialog')?.close();
    const back = state.back();
    await tick();
    if (state.screen.kind === 'list') {
      const opener = document.getElementById(sourceId ? editButtonId(sourceId) : newSourceButtonId);
      (opener ?? document.getElementById(pageTitleId))?.focus({ preventScroll: true });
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
      <Button id={newSourceButtonId} aria-haspopup="dialog" onclick={state.create}><PlusIcon />New skill source</Button>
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
    title={state.screen.kind === 'source' || state.screen.kind === 'connection' || state.screen.kind === 'setup' || (state.screen.kind === 'form' && state.screen.setup) ? 'New skill source' : 'Edit skill source'}
    titleId={dialogTitleId}
    close={closeEditor}
    closeDisabled={!state.canDismiss || connections.pending}
    closeLabel={connections.view.kind === 'create' || connections.view.kind === 'rotate' ? 'Close connection form' : 'Close'}
    dialogAttachment={attachEditorDialog}
  >
    <div class="modal-content">
      {#if state.screen.kind === 'source'}
        <section aria-labelledby={`${dialogTitleId}-source-type`}>
          <SetupProgress steps={publicSteps} current={1} />
          <h3 id={`${dialogTitleId}-source-type`}>Choose a source</h3>
          <div class="source-options">
            {#each sourceChoices as { access, label, description } (access)}
              {@const labelId = `${dialogTitleId}-${access}-label`}
              {@const descriptionId = `${dialogTitleId}-${access}-description`}
              <Button variant="secondary" class="source-card" data-skill-source-choice={access} aria-labelledby={labelId} aria-describedby={descriptionId} onclick={() => chooseSource(access)}>
                <span class="source-icon"><GitHubIcon /></span>
                <span><strong id={labelId}>{label}</strong><span id={descriptionId} class="source-description">{description}</span></span>
              </Button>
            {/each}
          </div>
        </section>
      {:else if state.screen.kind === 'connection'}
        <div>
          <SetupProgress steps={appSteps} current={2} />
          <GitHubAppConnectionsPanel state={connections} back={backInSetup} {focusStep}
            selection={{ id: state.screen.form.draft.connection_id, choose: state.chooseConnection, continueSetup: configureConnection }} />
        </div>
      {:else if state.screen.kind === 'opening'}
        <DelayedSpinner active={true} label="Loading skill source" inline />
      {:else if state.screen.kind === 'missing'}
        <p class="admin-message admin-message-error" role="alert">This skill source no longer exists.</p>
      {:else if state.screen.kind === 'read-failed'}
        <p class="admin-message admin-message-error" role="alert">Could not load this skill source.</p>
        <Button variant="secondary" onclick={retryOpen}>Retry</Button>
      {:else if state.screen.kind === 'form' && connections.view.kind !== 'closed'}
        {@const repository = gitHubRepositoryUrlSchema.safeParse(state.screen.draft.repository_url)}
        <GitHubAppConnectionsPanel state={connections} back={backToEditor} done={completeConnectionEdit} {focusStep} repositoryUrl={repository.success ? repository.data : ''} />
      {:else if state.screen.kind === 'form'}
        {@const app = state.screen.draft.access === 'github_app'}
        <div>
          {#if state.screen.setup}
            <SetupProgress steps={app ? appSteps : publicSteps} current={app ? 3 : 2} />
            <h3 tabindex="-1" data-skill-source-step>Configure source</h3>
          {/if}
          <SkillSourceForm form={state.screen} {state} {connections} {dialogTitleId} close={closeEditor} {focusStep} {changeAccess} {manageConnections} {backInSetup} />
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
        {@const app = state.screen.source.draft.access === 'github_app'}
        <div>
          <SetupProgress steps={app ? appSteps : publicSteps} current={(state.screen.step === 'review' ? 3 : 4) + (app ? 1 : 0)} />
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
      <AdminRecordList --record-actions-width="8.25rem" items={state.inventory.items} keyOf={(item: InventoryRow): string => item.id} label="Skill sources" recordHeading="Source" detailHeading="Configuration" emptyMessage="No skill sources configured.">
        {#snippet identity(item: InventoryRow)}
          {#if item.type === 'github'}
            <SkillSourceIdentity name={item.draft.name} reference={item.draft.repository_url} />
          {:else}
            <strong>{item.name}</strong>
          {/if}
        {/snippet}
        {#snippet detail(item: InventoryRow)}
          {#if item.type === 'github'}
            <SkillSourceRevision revision={item.revision} />
          {:else}
            Unsupported source · {item.provider}
          {/if}
        {/snippet}
        {#snippet actions(item: InventoryRow)}
          {#if item.type === 'github' && state.canEdit}
            <Button id={editButtonId(item.id)} variant="secondary" iconOnly aria-label={`Edit ${item.draft.name}`} tooltip="Edit skill source" aria-haspopup="dialog" onclick={() => state.open(item.id)}>
              <svg aria-hidden="true" focusable="false" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m15 4 5 5M4 20l5-1L21 7a2.1 2.1 0 0 0-5-5L4 14zM4 20h16" /></svg>
            </Button>
          {/if}
          {#if item.type === 'github' && state.canSync}
            <Button id={syncButtonId(item.id)} variant="secondary" iconOnly aria-label={`Preview sync for ${item.draft.name}`} tooltip="Preview sync" aria-haspopup="dialog" onclick={() => state.openSync(item.id)}>
              <svg aria-hidden="true" focusable="false" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20 5v5h-5M4 19v-5h5M4.6 9a8 8 0 0 1 13.2-3L20 10M4 14l2.2 4a8 8 0 0 0 13.2-3" /></svg>
            </Button>
          {/if}
          {#if item.type === 'github' && state.canDelete}
            <Button id={deleteButtonId(item.id)} variant="danger" iconOnly aria-label={`Delete ${item.draft.name}`} tooltip="Delete skill source" onclick={() => state.requestDelete(item.id)}>
              <svg aria-hidden="true" focusable="false" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M9 6V4h6v2M5 6l1 14h12l1-14M10 10v6M14 10v6" /></svg>
            </Button>
          {/if}
        {/snippet}
      </AdminRecordList>
    {:else}
      <ul class="verification-list">
        {#each state.inventory.items as item (item.id)}
          <li>
            {#if item.type === 'github'}
              {@render savedConfiguration(item)}
            {:else}
              <strong>{item.name}</strong> · Unsupported source · {item.provider}
            {/if}
          </li>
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
  .source-options { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); gap: .625rem; }
  .source-options :global(.source-card) { align-items: flex-start; justify-content: flex-start; gap: .75rem; min-height: 3.75rem; padding: .75rem; border-radius: var(--admin-radius-panel); border-color: var(--admin-border-strong); background: var(--admin-soft); text-align: start; white-space: normal; }
  .source-options :global(.source-card:hover) { background: var(--admin-accent-soft); border-color: var(--admin-accent); }
  .source-icon { font-size: 1.5rem; }
  .source-description { color: var(--admin-muted); display: block; font-size: .8125rem; font-weight: normal; margin-top: .25rem; }
  .metadata { color: var(--admin-muted); font-size: .85rem; overflow-wrap: anywhere; }
  .verification { margin-top: 1.5rem; }
  .verification h2 { font-size: 1rem; }
  .verification-list { padding-inline-start: 1.25rem; }
  .saved-fields { display: grid; gap: .375rem; font-size: .85rem; overflow-wrap: anywhere; }
  .saved-fields div { display: flex; flex-wrap: wrap; gap: .25rem .75rem; }
  .saved-fields dt { font-weight: 600; }
  .saved-fields dd { margin: 0; }
</style>
