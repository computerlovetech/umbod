<script lang="ts">
  import { httpTokenMaxLength, tokenFields } from '#lib/admin/portable-connectors/domain/http-authentication.js';
  import { httpAuthenticationLabels } from '#lib/components/shared/portable-connectors/http-setup-presentation.js';
  import PortableHttpDestinationFields from '#lib/components/shared/portable-connectors/PortableHttpDestinationFields.svelte';
  import Button from '../shared/Button.svelte';
  import WriteOnlyTokenField from '../shared/WriteOnlyTokenField.svelte';
  import type { PortableHttpAuthenticationState } from './portable-http-authentication-state.svelte.js';

  let { state, reload, disabled }: { state: PortableHttpAuthenticationState; reload: () => Promise<void>; disabled: boolean } = $props();
  const id = $props.id();
  const storedLabels = { none: 'No authentication', bearer: 'Bearer token stored', header_token: 'Header token stored' };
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
          <PortableHttpDestinationFields id={targetId} origin={target.origin} originInvalid={target.originInvalid}
            tokenHeader={target.tokenHeader} authenticationType={target.authenticationType} {disabled}
            changeOrigin={(value) => state.changeOrigin(target.id, value)}
            changeAuthentication={(value) => state.changeAuthenticationType(target.id, value)} />
          {#if target.authenticationType !== 'none'}
            <WriteOnlyTokenField id={`${targetId}-token`}
              name={tokenFields[target.authenticationType].name} label={httpAuthenticationLabels[target.authenticationType]}
              entry={target.tokenRequired ? 'required' : 'replace'}
              readonly={disabled} maxlength={httpTokenMaxLength}
              error={target.tokenError}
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
