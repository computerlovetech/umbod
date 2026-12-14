<script lang="ts">
  import AdminConfigurationField from './AdminConfigurationField.svelte';

  let { id, name, label, entry, draft, readonly, maxlength, error }: {
    id: string;
    name: string;
    label: string;
    entry: 'required' | 'optional' | 'retain' | 'replace';
    draft?: { value: string; change: (value: string) => void };
    readonly?: boolean;
    maxlength?: number;
    error?: string;
  } = $props();

  function changeDraft(event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) draft?.change(event.currentTarget.value);
  }
</script>

<AdminConfigurationField
  {id}
  {name}
  {label}
  type="password"
  autocomplete="new-password"
  value={draft?.value}
  oninput={draft && changeDraft}
  required={entry === 'required'}
  configuredSecret={entry === 'retain'}
  {readonly}
  {maxlength}
  invalid={error !== undefined}
  helperText={error ?? (entry === 'replace' ? 'Enter a new token to save changes.' : undefined)}
/>
