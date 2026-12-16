<script lang="ts">
  import { tick } from 'svelte';
  import type { GitHubAppConnectionsState } from '#lib/admin/skill-sources/github-app-connections-state.svelte.js';
  import type { EditableSkillSourceField } from '#lib/admin/skill-sources/skill-source-state-model.js';
  import type { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import GitHubIcon from '#lib/components/shared/GitHubIcon.svelte';
  import TextField from '#lib/components/shared/TextField.svelte';

  let { form, state, connections, dialogTitleId, close, focusStep, changeAccess, manageConnections, backInSetup }: {
    form: Extract<SkillSourcesState['screen'], { kind: 'form' }>;
    state: SkillSourcesState;
    connections: GitHubAppConnectionsState;
    dialogTitleId: string;
    close: () => void;
    focusStep: () => Promise<void>;
    changeAccess: (access: string) => void;
    manageConnections: () => void;
    backInSetup: () => void;
  } = $props();
  const id = $props.id();
  const accessOptions = [
    { value: 'public', label: 'Public' },
    { value: 'github_app', label: 'GitHub App' }
  ] as const;

  function chooseConnection(id: string): void {
    const connection = connections.connection(id);
    if (connection) state.chooseConnection(connection);
  }

  function focusNameWhenReady(fields: HTMLFieldSetElement): void {
    const dialog = fields.closest('dialog[open]');
    if (dialog && document.activeElement === dialog.querySelector('[data-dialog-title]')) {
      fields.querySelector<HTMLInputElement>('[data-skill-source-name]')?.focus();
    }
  }

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (!form.setup) {
      await state.save();
      return;
    }
    const editor = event.currentTarget;
    const submitter = event.submitter;
    await state.saveAndPreview();
    if (state.screen.kind === 'setup') {
      await focusStep();
      return;
    }
    await tick();
    if (!(editor instanceof HTMLFormElement) || !editor.isConnected) return;
    if (document.activeElement !== document.body && document.activeElement !== submitter) return;
    (editor.querySelector<HTMLElement>('[aria-invalid="true"]') ?? submitter)?.focus();
  }
</script>

<div>
  <p class="metadata"><GitHubIcon /> <span>{form.setup ? (form.draft.access === 'github_app' ? 'GitHub App' : 'GitHub Public') : 'GitHub'}{form.target.kind === 'edit' ? ` · Revision ${form.target.revision}` : ''}</span></p>
  {#if !form.setup && form.draft.access === 'github_app' && connections.notice}
    <p class="admin-message admin-message-success" role="status">{connections.notice}</p>
  {/if}
  {#if form.feedback.kind === 'saved'}
    <p class="admin-message admin-message-success" role="status">Configuration saved</p>
  {:else if form.feedback.kind === 'conflict'}
    <p class="admin-message admin-message-error" role="alert">This skill source changed since you opened it. Reload the latest configuration and reapply your changes.</p>
  {:else if form.feedback.kind === 'missing'}
    <p class="admin-message admin-message-error" role="alert">This skill source no longer exists.</p>
  {:else if form.feedback.kind === 'uncertain' && !form.feedback.checked}
    <p class="admin-message admin-message-error" role="alert">Could not confirm that the configuration was saved.</p>
  {:else if form.feedback.kind === 'repository'}
    <p class="admin-message admin-message-error" role="alert">
      {form.feedback.operation === 'save' ? 'Configuration not saved. ' : ''}{form.feedback.message}
    </p>
  {/if}

  {#if state.issues?.unmapped}
    <p class="admin-message admin-message-error" role="alert">The server rejected part of the configuration. Review the fields and try again.</p>
  {/if}
  {#if form.setup && state.issues?.fields.access}<p class="admin-message admin-message-error" role="alert">{state.issues.fields.access}</p>{/if}
  {#if form.setup && state.issues?.fields.connection_id}<p class="admin-message admin-message-error" role="alert">{state.issues.fields.connection_id}</p>{/if}
  {#if form.target.kind === 'create'}
    {#if form.target.check.kind === 'unavailable'}
      <p class="admin-message admin-message-error" role="alert">Could not check the configuration. Try again.</p>
    {:else if form.target.check.kind === 'checked' && form.feedback.kind !== 'uncertain'}
      <p class="admin-message admin-message-success" role="status">Repository, ref, and directory access checked.</p>
    {/if}
  {/if}

  {#if form.reloadFailed}
    <p class="admin-message admin-message-error" role="alert">Could not reload this skill source. Your draft is unchanged.</p>
  {/if}

  {#if state.canReload}
    <LoadingButton variant="secondary" loading={state.pending === 'detail'} label={form.feedback.kind === 'uncertain' ? 'Check saved configuration' : 'Reload latest configuration'} loadingLabel="Checking configuration" onclick={state.reload} />
  {:else if form.target.kind === 'create' && form.feedback.kind === 'uncertain'}
    <LoadingButton variant="secondary" loading={state.pending === 'list'} label="Refresh source list" loadingLabel="Refreshing source list" onclick={state.refreshList} />
  {/if}

  {#if form.feedback.kind !== 'missing'}
    <form onsubmit={submit}>
      <fieldset disabled={state.pending !== null} aria-labelledby={dialogTitleId} {@attach focusNameWhenReady}>
        {@render textField('name', 'Name', state.issues?.fields.name)}
        {@render textField('repository_url', 'Repository URL', state.issues?.fields.repository_url, 'https://github.com/owner/repository')}
        {@render textField('ref', 'Git ref', state.issues?.fields.ref)}
        {@render textField('directory', 'Directory', state.issues?.fields.directory)}
        {#if !form.setup}
          <div>
            <Select id={`${id}-access`} label="Access" options={accessOptions} value={form.draft.access} onchange={changeAccess}
              disabled={state.pending !== null} invalid={Boolean(state.issues?.fields.access)} describedBy={state.issues?.fields.access ? `${id}-access-error` : undefined} />
            {#if state.issues?.fields.access}
              <p class="field-error" id={`${id}-access-error`} role="alert">{state.issues.fields.access}</p>
            {/if}
          </div>
        {/if}
        {#if !form.setup && form.draft.access === 'github_app'}
          {@const issue = state.issues?.fields.connection_id}
          {@const options = connections.options(form.draft.repository_url, form.draft.connection_id)}
          <div {@attach connections.observeInventory}>
            <Select id={`${id}-connection`} label="Connection" {options}
              value={form.draft.connection_id} onchange={chooseConnection} disabled={state.pending !== null}
              invalid={Boolean(issue)} describedBy={`${id}-connection-message`} />
            <div id={`${id}-connection-message`}>
              {#if issue}<p class="field-error" role="alert">{issue}</p>{/if}
              {#if connections.listStatus === 'loading'}
                <p class="field-help" role="status">Loading connections…</p>
              {:else if connections.listStatus === 'failed'}
                <p class="field-help" role="alert">Could not load GitHub App connections.</p>
                <Button variant="secondary" onclick={connections.refresh}>Retry loading connections</Button>
              {:else if form.draft.connection_id && options.some((option) => option.value === form.draft.connection_id && option.disabled)}
                <p class="field-help">The saved connection is not in the inventory. Choose another connection to replace it.</p>
              {:else if !options.some((option) => !option.disabled)}
                <p class="field-help">No matching connection.</p>
              {/if}
            </div>
          </div>
          <div><Button variant="secondary" data-manage-skill-source-connections onclick={manageConnections}>Manage GitHub App connections</Button></div>
        {/if}
      </fieldset>
      <div class="actions">
        {#if state.canGoBackInSetup}<Button type="button" variant="secondary" onclick={backInSetup}>Back</Button>{/if}
        <Button type="button" variant="secondary" disabled={!state.canDismiss} onclick={close}>{form.feedback.kind === 'saved' ? 'Done' : 'Cancel'}</Button>
        {#if form.setup && form.feedback.kind !== 'uncertain'}
          {#if form.target.kind === 'create'}
            <Button type="button" variant="secondary" disabled={!state.canCheck} onclick={state.validate}>Check configuration</Button>
          {/if}
          <LoadingButton type="submit" loading={state.pending === 'save' || state.pending === 'validate'} disabled={form.target.kind === 'create' ? !state.canCheck : !state.canSave} label="Save source & preview" loadingLabel={state.pending === 'validate' ? 'Checking configuration' : 'Saving configuration'} />
        {:else if form.target.kind === 'edit'}
          <LoadingButton type="submit" loading={state.pending === 'save'} disabled={!state.canSave} label={form.setup ? 'Save source & preview' : 'Save configuration'} loadingLabel="Saving configuration" />
        {/if}
      </div>
    </form>
  {/if}
</div>

{#snippet textField(field: Exclude<EditableSkillSourceField, 'connection_id'>, label: string, message: string | undefined, placeholder?: string)}
  {@const descriptionId = `${id}-${field}-description`}
  <div>
    <TextField id={`${id}-${field}`} {label} {placeholder} value={form.draft[field]} readonly={form.setup && form.draft.access === 'github_app' && field === 'repository_url'} data-skill-source-name={field === 'name' ? '' : undefined} aria-invalid={Boolean(message)} aria-describedby={message ? descriptionId : undefined}
      oninput={(event: Event & { currentTarget: HTMLInputElement }) => state.change(field, event.currentTarget.value)} />
    {#if message}
      <p class="field-error" id={descriptionId} role="alert">{message}</p>
    {/if}
  </div>
{/snippet}

<style>
  .metadata { display: flex; align-items: center; gap: .5rem; color: var(--admin-muted); font-size: .875rem; margin: 0 0 1rem; }
  .actions { display: flex; flex-wrap: wrap; gap: .75rem; justify-content: flex-end; }
  form { margin-top: 1rem; }
  fieldset { display: grid; gap: .875rem; border: 0; margin: 0 0 1rem; min-width: 0; padding: 0; }
  .field-error, .field-help { font-size: .8125rem; margin: .3rem 0 0; }
  .field-error { color: var(--admin-danger-text); }
  .field-help { color: var(--admin-muted); }
</style>
