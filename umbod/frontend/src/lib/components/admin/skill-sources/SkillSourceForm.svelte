<script lang="ts">
  import type { SkillSourceDraft } from '#lib/admin/skill-sources/skill-source-state-model.js';
  import type { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import LoadingButton from '#lib/components/admin/shared/LoadingButton.svelte';
  import SegmentedRadio from '#lib/components/shared/SegmentedRadio.svelte';
  import TextField from '#lib/components/shared/TextField.svelte';

  let { form, state }: { form: Extract<SkillSourcesState['screen'], { kind: 'form' }>; state: SkillSourcesState } = $props();
  const id = $props.id();

  const accessOptions = [
    { value: 'public', label: 'Public' },
    { value: 'github_app', label: 'GitHub App' }
  ] as const;

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    void state.save();
  }
</script>

<section class="admin-panel source-form" aria-labelledby={`${id}-heading`}>
  <h2 id={`${id}-heading`}>{form.target.kind === 'create' ? 'New skill source' : 'Edit skill source'}</h2>
  <p class="metadata">GitHub{form.target.kind === 'edit' ? ` · Revision ${form.target.revision}` : ''}</p>
  {#if form.feedback.kind === 'saved'}
    <p class="admin-message admin-message-success" role="status">Configuration saved</p>
  {:else if form.feedback.kind === 'conflict'}
    <p class="admin-message admin-message-error" role="alert">This skill source changed since you opened it. Reload the latest configuration and reapply your changes.</p>
  {:else if form.feedback.kind === 'missing'}
    <p class="admin-message admin-message-error" role="alert">This skill source no longer exists.</p>
  {:else if form.feedback.kind === 'uncertain' && !form.feedback.checked}
    <p class="admin-message admin-message-error" role="alert">Could not confirm that the configuration was saved.</p>
  {:else if form.feedback.kind === 'invalid' && form.feedback.unmapped}
    <p class="admin-message admin-message-error" role="alert">The server rejected part of the configuration. Review the fields and try again.</p>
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
      <fieldset disabled={state.pending !== null} aria-labelledby={`${id}-heading`}>
        {@render textField('name', 'Name')}
        {@render textField('repository_url', 'Repository URL', 'https://github.com/owner/repository')}
        {@render textField('ref', 'Git ref')}
        {@render textField('directory', 'Directory')}
        <div>
          <SegmentedRadio label="Access" options={accessOptions} value={form.draft.access} onchange={state.setAccess} />
          {#if form.feedback.kind === 'invalid' && form.feedback.fields.access}
            <p class="field-error" role="alert">{form.feedback.fields.access}</p>
          {/if}
        </div>
        {#if form.draft.access === 'github_app'}
          {@render textField('connection_id', 'Connection ID')}
        {/if}
      </fieldset>
      <LoadingButton type="submit" loading={state.pending === 'save'} disabled={!state.canSave} label="Save configuration" loadingLabel="Saving configuration" />
    </form>
  {/if}
</section>

{#snippet textField(field: Exclude<keyof SkillSourceDraft, 'access'>, label: string, placeholder?: string)}
  {@const message = form.feedback.kind === 'invalid' ? form.feedback.fields[field] : undefined}
  <div>
    <TextField id={`${id}-${field}`} {label} {placeholder} value={form.draft[field]} aria-invalid={Boolean(message)} aria-describedby={message ? `${id}-${field}-error` : undefined}
      oninput={(event: Event & { currentTarget: HTMLInputElement }) => state.change(field, event.currentTarget.value)} />
    {#if message}
      <p class="field-error" id={`${id}-${field}-error`} role="alert">{message}</p>
    {/if}
  </div>
{/snippet}

<style>
  .source-form { max-width: 42rem; }
  h2 { font-size: 1.175rem; margin: 0; }
  .metadata { color: var(--admin-muted); font-size: .875rem; margin: .375rem 0 1rem; }
  form { margin-top: 1rem; }
  fieldset { display: grid; gap: .875rem; border: 0; margin: 0 0 1rem; min-width: 0; padding: 0; }
  .field-error { color: var(--admin-danger-text); font-size: .8125rem; margin: .3rem 0 0; }
</style>
