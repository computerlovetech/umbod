<script lang="ts">
  import ConfigurationField from '#lib/components/primitives/fields/ConfigurationField.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';

  let { field, label, value, message, change }: {
    field: Readonly<{ name: string; type: string; required: boolean; secret: boolean }>;
    label: string;
    value: string;
    message: string;
    change: (value: string) => void;
  } = $props();
  const id = $props.id();

  function input(event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) change(event.currentTarget.value);
  }
</script>

{#if !field.secret}
  {#if field.type === 'boolean'}
    <Select {id} {label} {value}
      options={[{ value: '', label: 'Choose a value' }, { value: 'true', label: 'True' }, { value: 'false', label: 'False' }]}
      invalid={Boolean(message)} describedBy={message ? `${id}-error` : undefined} onchange={change} />
  {:else}
    <ConfigurationField {id} name={field.name} {label} {value} required={field.required}
      autocomplete="off" invalid={Boolean(message)} describedBy={message ? `${id}-error` : undefined} oninput={input} />
  {/if}
  {#if message}<span id={`${id}-error`} role="alert">{message}</span>{/if}
{/if}

<style>
  [role="alert"] { color: var(--admin-danger); }
</style>
