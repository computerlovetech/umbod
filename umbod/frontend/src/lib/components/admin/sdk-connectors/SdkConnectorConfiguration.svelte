<script lang="ts">
  import { onMount, tick } from 'svelte';
  import BindingConsequences from '#lib/components/deletion-review/BindingConsequences.svelte';
  import SdkConfigurationFields from '#lib/components/domains/connectors/sdk/SdkConfigurationFields.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import type { EditorStep } from './target-editors.js';
  import type { SdkConfigurationWizardState } from './sdk-configuration-wizard-state.svelte.js';

  let { wizard }: { wizard: SdkConfigurationWizardState } = $props();
  const state = $derived(wizard.configuration);
  const id = $props.id();

  onMount(() => wizard.open());

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (wizard.busy) return;
    const previousStep = wizard.step;
    await wizard.advance();
    await focusStep(!!wizard.bindings.pending || wizard.step !== previousStep || state.checkStatus === 'rejected' || state.checkStatus === 'failed');
  }

  async function check(): Promise<void> {
    if (wizard.busy) return;
    await state.check();
    await focusStep(false);
  }

  async function back(): Promise<void> {
    wizard.back();
    await focusStep(true);
  }

  async function focusStep(focusHeading: boolean): Promise<void> {
    await tick();
    const invalidField = wizard.step.kind === 'configuration'
      ? document.getElementById(`${id}-form`)?.querySelector<HTMLElement>('[aria-invalid="true"]')
      : undefined;
    if (invalidField) invalidField.focus();
    else if (focusHeading) document.getElementById(`${id}-step`)?.focus();
  }
</script>

{#snippet panel(step: EditorStep)}
  <step.View editor={step.editor} disabled={wizard.busy} />
{/snippet}

<section aria-labelledby={`${id}-connector`}>
  <h3 id={`${id}-connector`}>{state.connector.name}</h3>
  {#if wizard.bindings.blocked}
    {#if wizard.saving}
      <p role="status">Securing the review…</p>
    {:else}
      <p role="alert">{wizard.bindings.error}</p>
      <Button variant="secondary" onclick={wizard.cancel}>Back to edit</Button>
    {/if}
  {:else if wizard.bindings.pending}
    {@const { review, changes } = wizard.bindings.pending}
    <h4 id={`${id}-step`} tabindex="-1">Review configuration changes</h4>
    <p>
      {#if state.snapshot?.published && review.target.removed.length}
        <strong class="error">Published · calls will stop</strong>
      {:else}
        <strong>{state.snapshot?.published ? 'Published' : 'Unpublished'}</strong>
      {/if}
    </p>
    <p>Connector <code>{review.target.connector_id}</code></p>
    <p>Active revision <code>{review.target.active_revision_id}</code></p>
    {#if changes.configuration === undefined}
      <p>{state.snapshot?.configuration === null ? 'Leave settings unsaved' : 'Keep existing settings'}</p>
    {:else}
      <p>Replace settings:</p>
      {#each Object.entries(changes.configuration) as [name, value] (name)}
        <div><bdi>{name}</bdi>: <code class="setting"><bdi>{state.reviewValue(name, value)}</bdi></code></div>
      {:else}
        <p>Empty configuration</p>
      {/each}
    {/if}
    {#if changes.configuration}
      {#each Object.keys(state.snapshot?.configuration ?? {}) as name (name)}
        {#if !Object.hasOwn(changes.configuration, name)}
          <p>Clear setting <bdi>{name}</bdi></p>
        {/if}
      {/each}
    {/if}
    {#each review.target.removed as target (target)}
      <p>Remove HTTP binding <strong>{target}</strong> · version <code>{changes.expected_http_versions?.[target]}</code></p>
    {/each}
    {#each review.target.updated as target (target)}
      {@const update = changes.http_targets[target]}
      {#if update}
        <p>{changes.expected_http_versions?.[target] ? 'Replace' : 'Configure'} <strong>{target}</strong> · {update.origin} · {update.authentication_type}
          {#if update.authentication_type === 'oauth2'}
            <br />Token endpoint: {update.token_endpoint}
            <br />Scopes: {update.scopes.join(' ') || 'None'}
          {/if}
        </p>
      {/if}
    {/each}
    {#if review.target.removed.length}
      <BindingConsequences consequences={review.consequences} />
    {:else}
      {#each review.consequences as consequence (consequence)}
        <p><bdi>{consequence}</bdi></p>
      {/each}
    {/if}
    <div class="footer">
      <Button variant="secondary" disabled={wizard.saving} onclick={wizard.cancel}>Back to edit</Button>
      {#if review.target.removed.length}
        <Button variant="danger" disabled={wizard.saving} onclick={wizard.confirm}>Remove and save</Button>
      {:else}
        <Button disabled={wizard.saving} onclick={wizard.confirm}>Confirm and save</Button>
      {/if}
    </div>
  {:else if wizard.bindings.uncertain}
    {#if wizard.saving}
      <p role="status">{wizard.bindings.cancelling ? 'Checking cancellation…' : 'Checking save status…'}</p>
    {:else}
      <p role="alert">{wizard.bindings.cancelling ? 'Could not confirm cancellation.' : 'Could not confirm the save.'} Check the review status before making changes.</p>
      <Button variant="secondary" onclick={wizard.inspect}>Check status</Button>
      {#if wizard.bindings.canStop}
        <Button variant="secondary" onclick={wizard.cancel}>Cancel pending review</Button>
      {/if}
    {/if}
  {:else if state.status === 'loading'}
    <p role="status">Loading configuration…</p>
  {:else if state.status === 'load-error'}
    <p role="alert">{wizard.committed ? 'Configuration saved, but the configuration could not be refreshed.' : 'Could not load the SDK connector configuration.'}</p>
    <Button variant="secondary" onclick={wizard.reloadConfiguration}>Reload configuration</Button>
  {:else}
    {#if wizard.steps.length > 1}
      <ol aria-label="Configuration steps" role="list">
        {#each wizard.steps as step, index (step.kind)}
          <li aria-current={wizard.step === step ? 'step' : undefined}>
            <span class="step-number">{index + 1}</span> {step.label}
          </li>
        {/each}
      </ol>
    {/if}
    <h4 id={`${id}-step`} tabindex="-1">{wizard.step.label}</h4>
    <form id={`${id}-form`} aria-labelledby={`${id}-step`} aria-busy={wizard.saving || state.checkStatus === 'checking' || state.probeStatus === 'testing'} onsubmit={submit} novalidate>
      {#if wizard.step.kind === 'configuration'}
        {#if state.fields.length}
          <SdkConfigurationFields {state} disabled={state.editingDisabled || wizard.saving} />
        {:else}
          <p>No configuration fields.</p>
        {/if}
      {:else if wizard.current}
        {@render panel(wizard.current)}
      {/if}
      {#if state.checkStatus === 'passed'}
        <span role="status">Settings check passed.</span>
      {:else if state.checkStatus === 'rejected' || state.checkStatus === 'failed'}
        {@const message = state.checkFeedback}
        <p class="error" role="alert">{message ? `Nothing was saved. ${message}` : 'Nothing was saved.'}</p>
      {/if}

      {#if wizard.savedConfiguration && state.probeStatus === 'success'}
        <span role="status">Connection successful.</span>
      {:else if wizard.savedConfiguration && state.probeStatus === 'failed'}
        <span class="error" role="alert">Connection test failed.</span>
      {:else if wizard.savedConfiguration && state.probeStatus === 'unavailable'}
        <span class="error" role="alert">Connection test unavailable.</span>
      {/if}

      {#if wizard.mixedRemoval}
        <span class="error" role="alert">Remove bindings separately from settings or replacements while published.</span>
      {:else if wizard.bindings.error}
        <span class="error" role="alert">{wizard.bindings.error}</span>
        <div><Button variant="secondary" disabled={wizard.saving} onclick={wizard.reloadConfiguration}>Reload configuration</Button></div>
      {:else if state.saveStatus === 'saved'}
        <span role="status">Configuration saved.</span>
      {:else if state.saveStatus === 'stale'}
        <span class="error" role="alert">The configuration or effective revision changed. Reload the saved configuration before trying again.</span>
        <div><Button variant="secondary" disabled={wizard.saving} onclick={wizard.reloadConfiguration}>Reload configuration</Button></div>
      {:else if state.saveStatus === 'save-error'}
        <span class="error" role="alert">Could not save the configuration. Check settings and re-enter any replacement credentials.</span>
      {/if}

      <div class="footer">
        {#if wizard.canGoBack}
          <Button variant="secondary" disabled={wizard.busy} onclick={back}>Back</Button>
        {/if}
        {#if wizard.step.kind === 'configuration' && state.supportsCheck()}
          <Button type="button" variant="secondary" disabled={wizard.busy} onclick={check}>{state.checkStatus === 'checking' ? 'Checking settings…' : 'Check settings'}</Button>
        {/if}
        {#if state.snapshot?.connection_test}
          <Button type="button" variant="secondary" disabled={!wizard.canTestConnection} onclick={wizard.testConnection}>
            {state.probeStatus === 'testing' ? 'Testing connection…' : 'Test connection'}
          </Button>
        {/if}
        {#if wizard.canSkipSettings}
          <Button variant="secondary" disabled={wizard.busy} onclick={wizard.skipSettings}>Skip settings for now</Button>
        {/if}
        {#if wizard.hasNext}
          <Button type="submit" disabled={wizard.busy}>Next</Button>
        {:else}
          <LoadingButton type="submit" label="Review changes"
            loadingLabel="Preparing review"
            loading={wizard.saving} disabled={!wizard.canSave} />
        {/if}
      </div>
    </form>
  {/if}
  {#if wizard.refreshFailed}
    <div class="refresh">
      <span class="error" role="alert">Could not refresh the workspace status.</span>
      <Button variant="secondary" size="compact" disabled={wizard.busy} onclick={wizard.refreshStatus}>Reload workspace status</Button>
    </div>
  {/if}
</section>

<style>
  section { padding-top: 1rem; min-width: 0; overflow-wrap: anywhere; }
  code { white-space: normal; overflow-wrap: anywhere; }
  .setting { white-space: pre-wrap; }
  h3 { font-size: 1.125rem; margin: 0 0 .875rem; }
  h4 { font-size: 1rem; margin: 0 0 .875rem; }
  ol { border-bottom: 1px solid var(--admin-border); display: flex; flex-wrap: wrap; gap: .5rem 1rem; list-style: none; margin: 0 0 1rem; padding: 0 0 .875rem; }
  li { align-items: center; color: var(--admin-muted); display: flex; font-size: .875rem; gap: .375rem; }
  li[aria-current='step'] { color: var(--admin-ink); font-weight: 650; }
  .step-number { align-items: center; background: var(--admin-soft); border-radius: 50%; display: inline-flex; height: 1.5rem; justify-content: center; width: 1.5rem; }
  [aria-current='step'] .step-number { background: var(--admin-ink); color: var(--admin-panel); }
  form { display: grid; gap: 1rem; }
  .footer { align-items: center; border-top: 1px solid var(--admin-border); display: flex; flex-wrap: wrap; gap: .75rem; justify-content: flex-end; padding-top: 1rem; }
  .refresh { align-items: center; display: flex; flex-wrap: wrap; gap: .75rem; margin-top: 1rem; }
  .error { color: var(--admin-danger); font-size: .8125rem; }
</style>
