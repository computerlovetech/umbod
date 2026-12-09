<script lang="ts">
  import { tick } from 'svelte';
  import type { EditableSkillSourceField } from '#lib/admin/skill-sources/skill-source-state-model.js';
  import type { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import LoadingButton from '#lib/components/admin/shared/LoadingButton.svelte';
  import GitHubIcon from '#lib/components/shared/GitHubIcon.svelte';
  import TextField from '#lib/components/shared/TextField.svelte';

  let { form, state, dialogTitleId, close, focusStep }: {
    form: Extract<SkillSourcesState['screen'], { kind: 'form' }>;
    state: SkillSourcesState;
    dialogTitleId: string;
    close: () => void;
    focusStep: () => Promise<void>;
  } = $props();
  const id = $props.id();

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
  <p class="metadata"><GitHubIcon /> <span>GitHub{form.target.kind === 'edit' ? ` · Revision ${form.target.revision}` : ''}</span></p>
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
        <div>
          <dl class="access-details">
            <div><dt>Access</dt><dd>{form.draft.access === 'github_app' ? 'GitHub App (unsupported)' : 'Public'}</dd></div>
            {#if form.draft.access === 'github_app'}
              <div><dt>Connection ID</dt><dd>{form.draft.connection_id}</dd></div>
            {/if}
          </dl>
          {#if form.draft.access === 'github_app'}
            <Button type="button" variant="secondary" onclick={state.usePublicAccess}>Use Public access</Button>
          {/if}
          {#if state.issues?.fields.access || state.issues?.fields.connection_id}
            <p class="field-error" role="alert">{state.issues.fields.access ?? state.issues.fields.connection_id}</p>
          {/if}
        </div>
      </fieldset>
      <div class="actions">
        <Button type="button" variant="secondary" disabled={!state.canDismiss} onclick={close}>{form.feedback.kind === 'saved' ? 'Done' : 'Cancel'}</Button>
        {#if form.setup && form.feedback.kind !== 'uncertain' && form.draft.access === 'public'}
          {#if form.target.kind === 'create'}
            <Button type="button" variant="secondary" disabled={!state.canCheck} onclick={state.validate}>Check configuration</Button>
          {/if}
          <LoadingButton type="submit" loading={state.pending === 'save' || state.pending === 'validate'} disabled={form.target.kind === 'create' ? !state.canCheck : !state.canSave} label="Save source & preview" loadingLabel={state.pending === 'validate' ? 'Checking configuration' : 'Saving configuration'} />
        {:else if form.target.kind === 'edit' && form.draft.access === 'public'}
          <LoadingButton type="submit" loading={state.pending === 'save'} disabled={!state.canSave} label={form.setup ? 'Save source & preview' : 'Save configuration'} loadingLabel="Saving configuration" />
        {/if}
      </div>
    </form>
  {/if}
</div>

{#snippet textField(field: EditableSkillSourceField, label: string, message: string | undefined, placeholder?: string)}
  <div>
    <TextField id={`${id}-${field}`} {label} {placeholder} value={form.draft[field]} data-skill-source-name={field === 'name' ? '' : undefined} aria-invalid={Boolean(message)} aria-describedby={message ? `${id}-${field}-error` : undefined}
      oninput={(event: Event & { currentTarget: HTMLInputElement }) => state.change(field, event.currentTarget.value)} />
    {#if message}
      <p class="field-error" id={`${id}-${field}-error`} role="alert">{message}</p>
    {/if}
  </div>
{/snippet}

<style>
  .metadata { display: flex; align-items: center; gap: .5rem; color: var(--admin-muted); font-size: .875rem; margin: 0 0 1rem; }
  .actions { display: flex; flex-wrap: wrap; gap: .75rem; justify-content: flex-end; }
  form { margin-top: 1rem; }
  fieldset { display: grid; gap: .875rem; border: 0; margin: 0 0 1rem; min-width: 0; padding: 0; }
  .access-details { display: grid; gap: .375rem; margin: 0 0 .5rem; overflow-wrap: anywhere; }
  .access-details div { display: flex; flex-wrap: wrap; gap: .25rem .75rem; }
  .access-details dt { font-weight: 600; }
  .access-details dd { margin: 0; }
  .field-error { color: var(--admin-danger-text); font-size: .8125rem; margin: .3rem 0 0; }
</style>
