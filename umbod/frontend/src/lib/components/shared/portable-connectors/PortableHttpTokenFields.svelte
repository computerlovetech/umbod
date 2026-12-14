<script lang="ts">
  import { httpTokenMaxLength, type TokenField } from '#lib/admin/portable-connectors/domain/http-authentication.js';
  import AdminConfigurationField from '#lib/components/admin/shared/AdminConfigurationField.svelte';
  import WriteOnlyTokenField from '#lib/components/admin/shared/WriteOnlyTokenField.svelte';

  let { id, fields, required, readonly, change }: {
    id: string;
    fields: readonly TokenField[];
    required: boolean;
    readonly: boolean;
    change: (slot: string, value: string) => void;
  } = $props();
</script>

{#each fields as field (field.slot)}
  {@const fieldId = `${id}-${field.slot}`}
  {#if field.header}
    <AdminConfigurationField id={`${fieldId}-header`} name={`token_headers.${field.slot}`}
      label={`Header for ${field.slot}`} readonly value={field.header} />
  {/if}
  <WriteOnlyTokenField id={`${fieldId}-token`}
    name={field.header ? `header_tokens.${field.slot}` : 'bearer_token'}
    label={field.header ? `Token for ${field.slot} (${field.header})` : 'Bearer token'}
    entry={required ? 'required' : 'replace'} {readonly} maxlength={httpTokenMaxLength}
    error={field.error} draft={{ value: field.value, change: (value: string): void => change(field.slot, value) }} />
{/each}
