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
  import SkillSourceSyncPanel from './SkillSourceSyncPanel.svelte';

  let { state }: { state: SkillSourcesState } = $props();
  const session = useWorkspaceSession();
  const dialogTitleId = $props.id();
  const pageTitleId = `${dialogTitleId}-page`;
  const steps = ['Provider', 'Configuration'];
  const providerLabels: Readonly<Record<SkillSourceType, string>> = { github: 'GitHub' };

  async function focusEditorControl(selector: string): Promise<void> {
    await tick();
    const dialog = document.getElementById(dialogTitleId)?.closest('dialog[open]');
    dialog?.querySelector<HTMLElement>(selector)?.focus();
  }

  function selectProvider(provider: SkillSourceType): void {
    state.selectProvider(provider);
    void focusEditorControl('[data-skill-source-name]');
  }

  function backToProvider(): void {
    state.chooseProvider();
    void focusEditorControl('[data-skill-source-provider]');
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
    title={state.screen.kind === 'provider' || (state.screen.kind === 'form' && state.screen.target.kind === 'create') ? 'New skill source' : 'Edit skill source'}
    titleId={dialogTitleId}
    close={closeEditor}
    closeDisabled={!state.canDismiss}
    initialFocus="[data-skill-source-provider]"
  >
    <div class="modal-content">
      {#if state.screen.kind === 'provider'}
        <section class="providers" aria-labelledby={`${dialogTitleId}-provider`}>
          <SetupProgress {steps} current={1} />
          <h3 id={`${dialogTitleId}-provider`}>Choose a provider</h3>
          {#each state.providers as provider (provider)}
            <Button type="button" variant="secondary" data-skill-source-provider onclick={() => selectProvider(provider)}>
              {#if provider === 'github'}
                <svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor" aria-hidden="true" focusable="false">
                  <path d="M10.226 17.284c-2.965-.36-5.054-2.493-5.054-5.256 0-1.123.404-2.336 1.078-3.144-.292-.741-.247-2.314.09-2.965.898-.112 2.111.36 2.83 1.01.853-.269 1.752-.404 2.853-.404 1.1 0 1.999.135 2.807.382.696-.629 1.932-1.1 2.83-.988.315.606.36 2.179.067 2.942.72.854 1.101 2 1.101 3.167 0 2.763-2.089 4.852-5.098 5.234.763.494 1.28 1.572 1.28 2.807v2.336c0 .674.561 1.056 1.235.786 4.066-1.55 7.255-5.615 7.255-10.646C23.5 6.188 18.334 1 11.978 1 5.62 1 .5 6.188.5 12.545c0 4.986 3.167 9.12 7.435 10.669.606.225 1.19-.18 1.19-.786V20.63a2.9 2.9 0 0 1-1.078.224c-1.483 0-2.359-.808-2.987-2.313-.247-.607-.517-.966-1.034-1.033-.27-.023-.359-.135-.359-.27 0-.27.45-.471.898-.471.652 0 1.213.404 1.797 1.235.45.651.921.943 1.483.943.561 0 .92-.202 1.437-.719.382-.381.674-.718.944-.943" />
                </svg>
              {/if}
              {providerLabels[provider]}
            </Button>
          {/each}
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
          {#if state.screen.target.kind === 'create'}
            <SetupProgress {steps} current={2} />
          {/if}
          <SkillSourceForm form={state.screen} {state} {dialogTitleId} close={closeEditor} {backToProvider} />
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
  .providers { display: grid; gap: .75rem; justify-items: stretch; }
  .providers h3 { font-size: 1rem; margin: 0; }
  .metadata { color: var(--admin-muted); font-size: .85rem; overflow-wrap: anywhere; }
  .verification { margin-top: 1.5rem; }
  .verification h2 { font-size: 1rem; }
  .verification-list { padding-inline-start: 1.25rem; }
  .saved-fields { display: grid; gap: .375rem; font-size: .85rem; overflow-wrap: anywhere; }
  .saved-fields div { display: flex; flex-wrap: wrap; gap: .25rem .75rem; }
  .saved-fields dt { font-weight: 600; }
  .saved-fields dd { margin: 0; }
</style>
