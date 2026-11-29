<script lang="ts">
  import { onMount } from 'svelte';
  import AdminConfigurationField from '../shared/AdminConfigurationField.svelte';
  import LoadingButton from '../shared/LoadingButton.svelte';
  import Select from '../shared/Select.svelte';
  import Button from '../shared/Button.svelte';
  import type { PortableConfigurationState } from './portable-configuration-state.svelte.js';

  let { state, onsaved }: { state: PortableConfigurationState; onsaved?: () => void } = $props();
  const id = $props.id();

  onMount(() => {
    const configuration = state;
    configuration.initialize();
    return configuration.resetCheck;
  });

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (await state.save()) onsaved?.();
  }

  function changeText(field: Parameters<PortableConfigurationState['change']>[0], event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) state.change(field, event.currentTarget.value);
  }
</script>

<section aria-labelledby={`${id}-configuration`}>
  <p class="eyebrow">Configuration</p>
  <h3 id={`${id}-configuration`}>{state.connector.name}</h3>
  {#if state.status === 'loading'}
    <p role="status">Loading configuration…</p>
  {:else if state.status === 'load-error'}
    <p role="alert">Could not load the portable connector configuration.</p>
    <Button variant="secondary" onclick={state.load}>Reload configuration</Button>
  {:else}
    <p class="guidance">Enter non-secret values only.</p>
    <form aria-labelledby={`${id}-configuration`} aria-busy={state.saveStatus === 'saving' || state.checkStatus === 'checking'} onsubmit={submit} novalidate>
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
              onchange={(choice) => state.change(field, choice === '' ? undefined : choice.slice('choice:'.length))}
              disabled={state.editingDisabled}
            />
          {:else}
            <AdminConfigurationField
              id={fieldId}
              name={field.name}
              label={field.label}
              value={state.value(field) ?? ''}
              required={field.required}
              readonly={state.editingDisabled}
              invalid={Boolean(message)}
              describedBy={message ? `${fieldId}-error` : undefined}
              oninput={(event) => changeText(field, event)}
            />
            {#if !field.required && state.value(field) !== undefined}
              <div><Button variant="quiet" size="compact" disabled={state.editingDisabled} onclick={() => state.change(field, undefined)}>Clear {field.label} value</Button></div>
            {/if}
          {/if}
          {#if message}<span class="error" id={`${fieldId}-error`} role="alert">{message}</span>{/if}
        </div>
      {:else}
        <p>No configuration fields.</p>
      {/each}
      <div class="actions">
        {#if state.checkAvailable}
          <LoadingButton type="button" variant="secondary" label="Check configuration" loadingLabel="Checking configuration"
            loading={state.checkStatus === 'checking'} disabled={state.checkingDisabled} onclick={state.check} />
        {/if}
        <LoadingButton type="submit" label="Save configuration" loadingLabel="Saving configuration" loading={state.saveStatus === 'saving'} disabled={state.savingDisabled} />
        {#if state.saveStatus === 'saved'}
          <span role="status">Configuration saved.</span>
        {:else if state.saveStatus === 'write-unconfirmed'}
          <span class="error" role="alert">Could not confirm the save. Reload the saved configuration before trying again.</span>
          <Button variant="secondary" onclick={state.load}>Reload configuration</Button>
        {:else if state.saveStatus === 'save-error'}
          <span class="error" role="alert">Could not save the configuration. Try again.</span>
        {/if}
      </div>
      {#if state.checkAvailable}
        {#if state.checkStatus === 'passed'}
          <span role="status">Configuration check passed.</span>
        {:else if state.checkStatus === 'rejected'}
          <span class="error" role="alert">The connector rejected this configuration.</span>
        {:else if state.checkStatus === 'failed'}
          <span class="error" role="alert">{state.checkFailure}</span>
        {/if}
      {/if}
    </form>
  {/if}
</section>

<style>
  section { padding-top: 1rem; }
  .eyebrow { color: var(--admin-accent); font: 11px var(--admin-mono); letter-spacing: .08em; margin: 0 0 .375rem; text-transform: uppercase; }
  h3 { font-size: 1.125rem; margin: 0 0 .875rem; }
  .guidance { color: var(--admin-muted); font-size: .8125rem; margin: 0 0 .875rem; }
  form { display: grid; gap: 1rem; max-width: 32rem; }
  .field { display: grid; gap: .3rem; }
  .actions { align-items: center; display: flex; flex-wrap: wrap; font-size: .8125rem; gap: .75rem; }
  .error { color: var(--admin-danger); font-size: .8125rem; }
</style>
