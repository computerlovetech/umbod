<script lang="ts">
  import { onMount, tick } from 'svelte';
  import AdminConfigurationField from '../shared/AdminConfigurationField.svelte';
  import LoadingButton from '../shared/LoadingButton.svelte';
  import Select from '../shared/Select.svelte';
  import Button from '../shared/Button.svelte';
  import PortableConnectorHttpAuthentication from './PortableConnectorHttpAuthentication.svelte';
  import type { PortableConfigurationState } from './portable-configuration-state.svelte.js';
  import type { PortableConfigurationWizardState } from './portable-configuration-wizard-state.svelte.js';

  let { wizard }: { wizard: PortableConfigurationWizardState } = $props();
  const state = $derived(wizard.configuration);
  const authentication = $derived(wizard.authentication);
  const id = $props.id();

  onMount(() => wizard.open());

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (wizard.busy) return;
    const previousStep = wizard.step;
    await wizard.advance();
    await focusStep(wizard.step !== previousStep || state.checkStatus === 'rejected' || state.checkStatus === 'failed');
  }

  async function back(): Promise<void> {
    wizard.back();
    await focusStep(true);
  }

  async function focusStep(focusHeading: boolean): Promise<void> {
    await tick();
    const invalidField = wizard.step.id === 'configuration'
      ? document.getElementById(`${id}-form`)?.querySelector<HTMLElement>('[aria-invalid="true"]')
      : undefined;
    if (invalidField) invalidField.focus();
    else if (focusHeading) document.getElementById(`${id}-step`)?.focus();
  }

  function changeText(field: Parameters<PortableConfigurationState['change']>[0], event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) state.change(field, event.currentTarget.value);
  }
</script>

<section aria-labelledby={`${id}-connector`}>
  <h3 id={`${id}-connector`}>{state.connector.name}</h3>
  {#if state.status === 'loading'}
    <p role="status">Loading configuration…</p>
  {:else if state.status === 'load-error'}
    <p role="alert">Could not load the portable connector configuration.</p>
    <Button variant="secondary" onclick={state.load}>Reload configuration</Button>
  {:else if authentication?.loading}
    <p role="status">Loading HTTP authentication…</p>
  {:else if authentication?.discoveryFailed}
    <PortableConnectorHttpAuthentication state={authentication} reload={wizard.reloadAuthentication} disabled={wizard.busy} />
  {:else}
    {#if wizard.steps.length > 1}
      <ol aria-label="Configuration steps" role="list">
        {#each wizard.steps as step, index (step.id)}
          <li aria-current={wizard.step === step ? 'step' : undefined}>
            <span class="step-number">{index + 1}</span> {step.label}
          </li>
        {/each}
      </ol>
    {/if}
    <h4 id={`${id}-step`} tabindex="-1">{wizard.step.label}</h4>
    <form id={`${id}-form`} aria-labelledby={`${id}-step`} aria-busy={wizard.saving || state.checkStatus === 'checking'} onsubmit={submit} novalidate>
      {#if wizard.step.id === 'configuration'}
        {@render configurationFields()}
      {:else if authentication}
        <PortableConnectorHttpAuthentication state={authentication} reload={wizard.reloadAuthentication} disabled={wizard.busy} />
      {/if}
      {#if state.checkStatus === 'rejected' || state.checkStatus === 'failed'}
        {@const message = state.checkFeedback}
        <p class="error" role="alert">{message ? `Nothing was saved. ${message}` : 'Nothing was saved.'}</p>
      {/if}

      {#if state.saveStatus === 'saved'}
        <span role="status">Configuration saved.</span>
      {:else if state.saveStatus === 'write-unconfirmed'}
        <span class="error" role="alert">Could not confirm the save. Reload the saved configuration before trying again.</span>
        <div><Button variant="secondary" onclick={state.load}>Reload configuration</Button></div>
      {:else if state.saveStatus === 'save-error'}
        <span class="error" role="alert">Could not save the configuration. Try again.</span>
      {/if}

      <div class="footer">
        {#if wizard.canGoBack}
          <Button variant="secondary" disabled={wizard.busy} onclick={back}>Back</Button>
        {/if}
        {#if wizard.hasNext}
          <Button type="submit" disabled={wizard.busy}>Next</Button>
        {:else}
          <LoadingButton type="submit" label="Save configuration"
            loadingLabel={state.checkStatus === 'checking' ? 'Checking configuration' : 'Saving configuration'}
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

{#snippet configurationFields()}
  {#each state.fields as field (field.name)}
    {@const fieldId = `${id}-${field.name}`}
    {@const message = state.errorFor(field)}
    <div class="field">
      {#if field.choices.length}
        {@const value = state.value(field)}
        <Select
          id={fieldId}
          label={field.required ? `${field.label} (required)` : field.label}
          value={value === undefined ? '' : `choice:${value}`}
          options={[
            { value: '', label: field.required ? 'Choose an option' : 'No value', disabled: field.required },
            ...field.choices.map((choice) => ({ value: `choice:${choice}`, label: choice || '(Empty string)' }))
          ]}
          onchange={(choice: string): void => state.change(field, choice === '' ? undefined : choice.slice('choice:'.length))}
          disabled={state.editingDisabled || wizard.saving}
          invalid={Boolean(message)}
          describedBy={message ? `${fieldId}-error` : undefined}
        />
      {:else}
        <AdminConfigurationField
          id={fieldId}
          name={field.name}
          label={field.label}
          value={state.value(field) ?? ''}
          required={field.required}
          readonly={state.editingDisabled || wizard.saving}
          invalid={Boolean(message)}
          describedBy={message ? `${fieldId}-error` : undefined}
          oninput={(event) => changeText(field, event)}
        />
        {#if !field.required && state.value(field) !== undefined}
          <div><Button variant="quiet" size="compact" disabled={state.editingDisabled || wizard.saving} onclick={() => state.change(field, undefined)}>Clear {field.label} value</Button></div>
        {/if}
      {/if}
      {#if message}<span class="error" id={`${fieldId}-error`} role="alert">{message}</span>{/if}
    </div>
  {:else}
    <p>No configuration fields.</p>
  {/each}
{/snippet}

<style>
  section { padding-top: 1rem; }
  h3 { font-size: 1.125rem; margin: 0 0 .875rem; }
  h4 { font-size: 1rem; margin: 0 0 .875rem; }
  ol { border-bottom: 1px solid var(--admin-border); display: flex; flex-wrap: wrap; gap: .5rem 1rem; list-style: none; margin: 0 0 1rem; padding: 0 0 .875rem; }
  li { align-items: center; color: var(--admin-muted); display: flex; font-size: .875rem; gap: .375rem; }
  li[aria-current='step'] { color: var(--admin-ink); font-weight: 650; }
  .step-number { align-items: center; background: var(--admin-soft); border-radius: 50%; display: inline-flex; height: 1.5rem; justify-content: center; width: 1.5rem; }
  [aria-current='step'] .step-number { background: var(--admin-ink); color: var(--admin-panel); }
  form { display: grid; gap: 1rem; }
  .field { display: grid; gap: .3rem; }
  .footer { align-items: center; border-top: 1px solid var(--admin-border); display: flex; flex-wrap: wrap; gap: .75rem; justify-content: flex-end; padding-top: 1rem; }
  .refresh { align-items: center; display: flex; flex-wrap: wrap; gap: .75rem; margin-top: 1rem; }
  .error { color: var(--admin-danger); font-size: .8125rem; }
</style>
