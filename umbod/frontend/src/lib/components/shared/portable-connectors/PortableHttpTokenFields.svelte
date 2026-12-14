<script lang="ts">
  import type { HttpTargetDraft } from './http-target-draft.svelte.js';
  import { httpTokenMaxLength, type OAuthCredentials } from '#lib/portable-http.js';
  import AdminConfigurationField from '#lib/components/admin/shared/AdminConfigurationField.svelte';
  import WriteOnlyTokenField from '#lib/components/admin/shared/WriteOnlyTokenField.svelte';

  let { id, draft, required, readonly }: {
    id: string;
    draft: HttpTargetDraft;
    required: boolean;
    readonly: boolean;
  } = $props();

  function update(field: keyof OAuthCredentials, event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) draft.changeOAuth(field, event.currentTarget.value);
  }
</script>

{#if draft.authenticationType === 'oauth2'}
  {@const endpointError = draft.oauth.token_endpoint ? draft.oauthError('token_endpoint') : undefined}
  {@const scopeError = draft.oauthError('scopes')}
  <AdminConfigurationField id={`${id}-token-endpoint`} name="token_endpoint" label="OAuth2 token endpoint"
    type="url" autocomplete="off" {readonly} required value={draft.oauth.token_endpoint}
    invalid={!!endpointError} helperText={endpointError} oninput={(event: Event): void => update('token_endpoint', event)} />
  {#if draft.requirements.scopes?.length}
    <p>Required scopes: <code>{draft.requirements.scopes.join(' ')}</code></p>
  {/if}
  <AdminConfigurationField id={`${id}-scopes`} name="scopes" label="Scopes (space-separated)"
    autocomplete="off" {readonly} value={draft.scopeText} invalid={!!scopeError} helperText={scopeError}
    oninput={(event: Event): void => update('scopes', event)} />
  {#each (['client_id', 'client_secret'] as const) as field (field)}
    {@const error = draft.oauth[field] ? draft.oauthError(field) : undefined}
    <AdminConfigurationField id={`${id}-${field}`} name={field} label={field === 'client_id' ? 'Client ID' : 'Client secret'}
      type="password" autocomplete="new-password" {readonly} {required} value={draft.oauth[field]}
      maxlength={field === 'client_id' ? 256 : httpTokenMaxLength} invalid={!!error} helperText={error}
      oninput={(event: Event): void => update(field, event)} />
  {/each}
{/if}
{#each draft.fields as field (field.slot)}
  {@const fieldId = `${id}-${field.slot}`}
  {#if field.header}
    <AdminConfigurationField id={`${fieldId}-header`} name={`token_headers.${field.slot}`}
      label={`Header for ${field.slot}`} readonly value={field.header} />
  {/if}
  <WriteOnlyTokenField id={`${fieldId}-token`}
    name={field.header ? `header_tokens.${field.slot}` : 'bearer_token'}
    label={field.header ? `Token for ${field.slot} (${field.header})` : 'Bearer token'}
    entry={required ? 'required' : 'replace'} {readonly} maxlength={httpTokenMaxLength}
    error={field.error} draft={{ value: field.value, change: (value: string): void => draft.changeToken(field.slot, value) }} />
{/each}
