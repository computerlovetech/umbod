<script lang="ts">
  import { formatFieldLabel } from '#lib/admin/connectors.js';
  import type { NativeField } from '#lib/admin/native-setup/domain.js';
  import ConfigurationField from '#lib/components/primitives/fields/ConfigurationField.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import NativeSetupField from '#lib/components/domains/connectors/setup/NativeSetupField.svelte';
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
      {#if field.secret}
        <ConfigurationField id={fieldId} name={field.name} {label} type="password"
          value={state.value(field)} required={field.required} configuredSecret={state.retainSecrets}
          autocomplete="off" invalid={Boolean(message)} describedBy={message ? `${fieldId}-error` : undefined}
          oninput={(event: Event): void => change(field, event)} />
        {#if message}<span id={`${fieldId}-error`} role="alert">{message}</span>{/if}
      {:else}
        <NativeSetupField {field} {label} {message} value={state.value(field)} change={(value: string): void => state.change(field, value)} />
      {/if}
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
