<script lang="ts">
  import { formatFieldLabel } from '#lib/admin/connectors.js';
  import type { NativeField } from '#lib/admin/native-setup/domain.js';
  import AdminConfigurationField from '#lib/components/admin/shared/AdminConfigurationField.svelte';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import Select from '#lib/components/admin/shared/Select.svelte';
  import SetupFrame from './SetupFrame.svelte';
  import type { NativeSetupState } from './native-setup-state.svelte.js';

  let { state }: { state: NativeSetupState } = $props();
  const id = $props.id();

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    state.approve();
  }

  function change(field: NativeField, event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) state.change(field, event.currentTarget.value);
  }
</script>

<SetupFrame {state}>
  <header>
    <h2>{state.connector}</h2>
    <code>{state.connectorId}</code>
  </header>
  <form method="post" autocomplete="off" novalidate onsubmit={submit}>
    {#each state.fields as field (field.name)}
      {@const fieldId = `${id}-${field.name}`}
      {@const message = state.error(field)}
      {@const label = formatFieldLabel(field.name)}
      {#if field.type === 'boolean' && !field.secret}
        <Select id={fieldId} {label} value={state.value(field)}
          options={[{ value: '', label: 'Choose a value' }, { value: 'true', label: 'True' }, { value: 'false', label: 'False' }]}
          invalid={Boolean(message)} describedBy={message ? `${fieldId}-error` : undefined}
          onchange={(value: string): void => state.change(field, value)} />
      {:else}
        <AdminConfigurationField id={fieldId} name={field.name} {label} type={field.secret ? 'password' : 'text'}
          value={state.value(field)} required={field.required} configuredSecret={field.secret && state.retainSecrets}
          autocomplete="off" invalid={Boolean(message)} describedBy={message ? `${fieldId}-error` : undefined}
          oninput={(event: Event): void => change(field, event)} />
      {/if}
      {#if message}<span id={`${fieldId}-error`} role="alert">{message}</span>{/if}
    {/each}
    {#if state.notice}<p role="alert">{state.notice}</p>{/if}
    <div class="actions">
      <Button type="submit">Save settings</Button>
      <Button variant="secondary" onclick={state.cancel}>Cancel setup</Button>
    </div>
  </form>
</SetupFrame>

<style>
  header, form { min-width: 0; overflow-wrap: anywhere; }
  h2 { margin: 0 0 .25rem; font-size: 1.125rem; }
  code { color: var(--admin-muted); }
  form { display: grid; gap: .75rem; }
  [role="alert"] { margin: 0; color: var(--admin-danger); }
  .actions { display: flex; flex-wrap: wrap; gap: .5rem; }
</style>
