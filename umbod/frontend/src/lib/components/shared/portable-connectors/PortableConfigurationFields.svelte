<script lang="ts">
  import AdminConfigurationField from '#lib/components/admin/shared/AdminConfigurationField.svelte';
  import Select from '#lib/components/admin/shared/Select.svelte';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import type { ConfigurationFields, RuntimeField } from './configuration-draft.js';

  let { state, disabled }: { state: ConfigurationFields; disabled: boolean } = $props();
  const id = $props.id();

  function changeText(field: RuntimeField, event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) state.change(field, event.currentTarget.value);
  }
</script>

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
        disabled={disabled}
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
        readonly={disabled}
        invalid={Boolean(message)}
        describedBy={message ? `${fieldId}-error` : undefined}
        oninput={(event: Event): void => changeText(field, event)}
      />
      {#if !field.required && state.value(field) !== undefined}
        <div><Button variant="quiet" size="compact" disabled={disabled} onclick={() => state.change(field, undefined)}>Clear {field.label} value</Button></div>
      {/if}
    {/if}
    {#if message}<span class="error" id={`${fieldId}-error`} role="alert">{message}</span>{/if}
  </div>
{/each}

<style>
  .field { display: grid; gap: .3rem; }
  .error { color: var(--admin-danger); font-size: .8125rem; }
</style>
