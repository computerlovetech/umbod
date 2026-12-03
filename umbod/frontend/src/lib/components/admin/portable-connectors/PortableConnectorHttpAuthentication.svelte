<script lang="ts">
  import { bearerTokenMaxLength, httpsOriginMessage } from '#lib/admin/portable-connectors/domain/http-authentication.js';
  import AdminConfigurationField from '../shared/AdminConfigurationField.svelte';
  import Button from '../shared/Button.svelte';
  import Select from '../shared/Select.svelte';
  import WriteOnlyBearerTokenField from '../shared/WriteOnlyBearerTokenField.svelte';
  import type { PortableHttpAuthenticationState } from './portable-http-authentication-state.svelte.js';

  let { state, reload, disabled }: { state: PortableHttpAuthenticationState; reload: () => Promise<void>; disabled: boolean } = $props();
  const id = $props.id();
  const options = [
    { value: 'none', label: 'No authentication' },
    { value: 'bearer', label: 'Bearer token' }
  ];
  const storedLabels = { none: 'No authentication', bearer: 'Bearer token stored' };

  function inputValue(event: Event): string {
    return event.currentTarget instanceof HTMLInputElement ? event.currentTarget.value : '';
  }
</script>

<div class="targets">
    {#if state.notice}
      {@const saved = state.notice.kind === 'success'}
      <p class={saved ? 'success' : 'error'} role={saved ? 'status' : 'alert'}>{state.notice.message}</p>
      {#if !saved && state.reloadAllowed}
        <div><Button variant="secondary" size="compact" {disabled} onclick={reload}>Reload HTTP authentication</Button></div>
      {/if}
    {/if}
    {#each state.targets as target (target.id)}
      {@const targetId = `${id}-${target.id}`}
      <section aria-labelledby={targetId}>
        <div class="row">
          <h4 id={targetId}>{target.id}</h4>
          <span>{target.remove ? 'Will be removed' : target.storedAuthenticationType ? storedLabels[target.storedAuthenticationType] : 'Not configured'}</span>
        </div>
        <p>{target.description}</p>
        {#if !target.remove}
          <AdminConfigurationField id={`${targetId}-origin`} name="origin" label="HTTPS origin"
            type="url" autocomplete="off" readonly={disabled} value={target.origin}
            invalid={target.originInvalid} helperText={target.originInvalid ? httpsOriginMessage : undefined}
            oninput={(event) => state.changeOrigin(target.id, inputValue(event))} />
          <Select id={`${targetId}-type`} label="Authentication type" value={target.authenticationType}
            {options} {disabled} onchange={(value) => state.changeAuthenticationType(target.id, value)} />
          {#if target.authenticationType === 'bearer'}
            <WriteOnlyBearerTokenField id={`${targetId}-token`} name="bearer_token"
              entry={target.tokenRequired ? 'required' : 'replace'}
              readonly={disabled} maxlength={bearerTokenMaxLength}
              error={target.tokenInvalid ? 'Enter a valid bearer token without spaces.' : target.tokenRequired && !target.token ? 'Enter a bearer token.' : undefined}
              draft={{ value: target.token, change: (value) => state.changeToken(target.id, value) }} />
          {/if}
        {/if}
        {#if target.storedAuthenticationType}
          <div class="actions">
            <Button variant={target.remove ? 'secondary' : 'danger'} size="compact" {disabled}
              onclick={() => state.toggleRemoval(target.id)}>{target.remove ? 'Undo removal' : 'Remove'}</Button>
          </div>
        {/if}
      </section>
    {/each}
</div>

<style>
  .targets { display: grid; gap: .75rem; }
  .row, .actions { align-items: center; display: flex; flex-wrap: wrap; gap: .5rem; justify-content: space-between; }
  .actions { justify-content: flex-end; }
  h4, p { margin: 0; }
  h4 { font: 650 .875rem var(--admin-mono); }
  p, span { color: var(--admin-muted); font-size: .875rem; overflow-wrap: anywhere; }
  .error { color: var(--admin-danger); }
  .success { color: var(--admin-accent); }
  section { background: var(--admin-soft); border-radius: var(--admin-radius); display: grid; gap: .75rem; min-width: 0; padding: .75rem; }
</style>
