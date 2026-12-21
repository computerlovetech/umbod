<script lang="ts">
  import type { Snippet } from 'svelte';
  import ConfigurationField from '#lib/components/primitives/fields/ConfigurationField.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import type { SelectOption } from '#lib/components/primitives/selection/select-state.svelte.js';
  import type { PolicyForm, PolicyProposal } from './policy-form.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';

  const clientOptions: SelectOption[] = [
    { value: 'automatic', label: 'Automatic registration' },
    { value: 'preconfigured_public', label: 'Use an existing client ID' },
    { value: 'preconfigured_confidential', label: 'Use an existing client ID and secret' }
  ];
  const explicitOptions: SelectOption[] = [
    { value: 'dynamic_public', label: 'Automatic registration · public' },
    { value: 'dynamic_confidential', label: 'Automatic registration · confidential' },
    ...clientOptions.slice(1)
  ];
  const authenticationOptions: SelectOption[] = [
    { value: 'client_secret_basic', label: 'Basic (client_secret_basic)' },
    { value: 'client_secret_post', label: 'POST (client_secret_post)' }
  ];
  let { form, idPrefix, proposal, scopes, discoveredIssuer, onClientSelection, explicit = false }: { explicit?: boolean; form: PolicyForm; idPrefix: string; proposal?: PolicyProposal; scopes?: Snippet; discoveredIssuer?: string; onClientSelection?: (value: string) => void | Promise<void> } = $props();
</script>

<div class="fields">
  <Select id={`${idPrefix}-client-kind`} label="OAuth application setup" options={explicit ? explicitOptions : clientOptions} value={explicit ? form.kind : form.clientSelection} onchange={onClientSelection ?? form.setKind} />
  {#if proposal}<p>Discovered issuer: <code>{proposal.issuer}</code></p><Button variant="secondary" onclick={(): void => form.set('issuer', proposal.issuer)}>Use discovered issuer</Button>{/if}
  {#if explicit || !form.automatic}
    <ConfigurationField id={`${idPrefix}-issuer`} name="issuer" label="Exact HTTPS issuer URL" type="url" placeholder="https://auth.example.com" readonly={!!discoveredIssuer} value={discoveredIssuer ?? form.issuer} required={!form.automatic} oninput={(event) => form.set('issuer', (event.currentTarget as HTMLInputElement).value)} />
  {/if}
  {#if !form.automatic}
    <ConfigurationField id={`${idPrefix}-client-id`} name="clientId" label="Client ID" placeholder="Client ID from the provider" value={form.clientId} required oninput={(event) => form.set('clientId', (event.currentTarget as HTMLInputElement).value)} />
  {/if}
  {#if form.automatic && form.automaticSupported}
    <p>Application credentials will be obtained automatically when a user connects. Each user signs in with their own account.</p>
  {/if}
  {#if form.kind === 'preconfigured_confidential' || (explicit && form.kind === 'dynamic_confidential')}
    {#if form.configured}<p>Client secret configured. Enter a fresh secret to save.</p>{/if}
    <Select id={`${idPrefix}-auth-method`} label="Token endpoint authentication" options={authenticationOptions} value={form.method} onchange={form.setMethod} />
  {/if}
  {#if form.kind === 'preconfigured_confidential'}
    <ConfigurationField id={`${idPrefix}-client-secret`} name="clientSecret" label="Fresh client secret" placeholder="Client secret from the provider" type="password" autocomplete="new-password" required value={form.secret} oninput={(event) => form.set('secret', (event.currentTarget as HTMLInputElement).value)} />
  {/if}
  {#if scopes}
    {@render scopes()}
  {:else}
    <ConfigurationField id={`${idPrefix}-scopes`} name="scopes" label="Requested scopes" placeholder="Space-separated scope tokens" value={form.scopes} oninput={(event) => form.set('scopes', (event.currentTarget as HTMLInputElement).value)} />
    {#if proposal?.scopes.length}<Button variant="secondary" onclick={() => form.set('scopes', proposal.scopes.join(' '))}>Use selected scopes</Button>{/if}
  {/if}
</div>

<style>
  .fields { display: grid; gap: 12px; min-width: 0; }
  p { color: var(--admin-muted); font-size: 13px; margin: 0; }
</style>
