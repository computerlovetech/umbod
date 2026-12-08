<script lang="ts">
  import { tick } from 'svelte';
  import type { SkillSourceDraft } from '#lib/admin/skill-sources/skill-source-state-model.js';
  import type { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import LoadingButton from '#lib/components/admin/shared/LoadingButton.svelte';
  import SegmentedRadio from '#lib/components/shared/SegmentedRadio.svelte';
  import TextField from '#lib/components/shared/TextField.svelte';

  let { form, state, dialogTitleId, close, backToProvider }: {
    form: Extract<SkillSourcesState['screen'], { kind: 'form' }>;
    state: SkillSourcesState;
    dialogTitleId: string;
    close: () => void;
    backToProvider: () => void;
  } = $props();
  const id = $props.id();

  const accessOptions = [
    { value: 'public', label: 'Public' },
    { value: 'github_app', label: 'GitHub App' }
  ] as const;

  function focusNameWhenReady(fields: HTMLFieldSetElement): void {
    const dialog = fields.closest('dialog[open]');
    if (dialog && document.activeElement === dialog.querySelector('[data-dialog-title]')) {
      fields.querySelector<HTMLInputElement>('[data-skill-source-name]')?.focus();
    }
  }

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (form.target.kind !== 'create') {
      await state.save();
      return;
    }
    const editor = event.currentTarget;
    const submitter = event.submitter;
    await state.validate();
    await tick();
    if (!(editor instanceof HTMLFormElement) || !editor.isConnected) return;
    if (document.activeElement !== document.body && document.activeElement !== submitter) return;
    (editor.querySelector<HTMLElement>('[aria-invalid="true"]') ?? submitter)?.focus();
  }
</script>

<div>
  <p class="metadata">GitHub{form.target.kind === 'edit' ? ` · Revision ${form.target.revision}` : ''}</p>
  {#if form.feedback.kind === 'saved'}
    <p class="admin-message admin-message-success" role="status">Configuration saved</p>
  {:else if form.feedback.kind === 'conflict'}
    <p class="admin-message admin-message-error" role="alert">This skill source changed since you opened it. Reload the latest configuration and reapply your changes.</p>
  {:else if form.feedback.kind === 'missing'}
    <p class="admin-message admin-message-error" role="alert">This skill source no longer exists.</p>
  {:else if form.feedback.kind === 'uncertain' && !form.feedback.checked}
    <p class="admin-message admin-message-error" role="alert">Could not confirm that the configuration was saved.</p>
  {/if}

  {#if state.issues?.unmapped}
    <p class="admin-message admin-message-error" role="alert">The server rejected part of the configuration. Review the fields and try again.</p>
  {/if}
  {#if form.target.kind === 'create'}
    {#if form.target.check.kind === 'unavailable'}
      <p class="admin-message admin-message-error" role="alert">Could not check the configuration. Try again.</p>
    {:else if form.target.check.kind === 'checked' && form.feedback.kind !== 'uncertain'}
      <p class="admin-message admin-message-success" role="status">Configuration is valid. Repository access hasn’t been checked.</p>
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
          <SegmentedRadio label="Access" options={accessOptions} value={form.draft.access} onchange={state.setAccess} />
          {#if state.issues?.fields.access}
            <p class="field-error" role="alert">{state.issues.fields.access}</p>
          {/if}
        </div>
        {#if form.draft.access === 'github_app'}
          {@render textField('connection_id', 'Connection ID', state.issues?.fields.connection_id)}
        {/if}
      </fieldset>
      <div class="actions">
        {#if form.target.kind === 'create' && form.feedback.kind !== 'uncertain'}
          <Button type="button" variant="secondary" disabled={!state.canChooseProvider} onclick={backToProvider}>Back</Button>
        {:else}
          <Button type="button" variant="secondary" disabled={state.pending !== null} onclick={close}>{form.feedback.kind === 'saved' ? 'Done' : 'Cancel'}</Button>
        {/if}
        {#if form.target.kind === 'edit'}
          <LoadingButton type="submit" loading={state.pending === 'save'} disabled={!state.canSave} label="Save configuration" loadingLabel="Saving configuration" />
        {:else if form.feedback.kind !== 'uncertain'}
          <LoadingButton type="submit" variant="secondary" loading={state.pending === 'validate'} disabled={state.pending !== null} label="Check configuration" loadingLabel="Checking configuration" />
          <LoadingButton type="button" onclick={state.save} loading={state.pending === 'save'} disabled={!state.canSave} label="Add skill source" loadingLabel="Adding skill source" />
        {/if}
      </div>
    </form>
  {/if}
</div>

{#snippet textField(field: Exclude<keyof SkillSourceDraft, 'access'>, label: string, message: string | undefined, placeholder?: string)}
  <div>
    <TextField id={`${id}-${field}`} {label} {placeholder} value={form.draft[field]} data-skill-source-name={field === 'name' ? '' : undefined} aria-invalid={Boolean(message)} aria-describedby={message ? `${id}-${field}-error` : undefined}
      oninput={(event: Event & { currentTarget: HTMLInputElement }) => state.change(field, event.currentTarget.value)} />
    {#if message}
      <p class="field-error" id={`${id}-${field}-error`} role="alert">{message}</p>
    {/if}
  </div>
{/snippet}

<style>
  .metadata { color: var(--admin-muted); font-size: .875rem; margin: 0 0 1rem; }
  .actions { display: flex; flex-wrap: wrap; gap: .75rem; justify-content: flex-end; }
  form { margin-top: 1rem; }
  fieldset { display: grid; gap: .875rem; border: 0; margin: 0 0 1rem; min-width: 0; padding: 0; }
  .field-error { color: var(--admin-danger-text); font-size: .8125rem; margin: .3rem 0 0; }
</style>
