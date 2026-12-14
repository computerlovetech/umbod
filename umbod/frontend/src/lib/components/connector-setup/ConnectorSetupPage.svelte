<script lang="ts">
  import SetupFrame from './SetupFrame.svelte';
  import { httpTokenMaxLength, tokenFields } from '#lib/admin/portable-connectors/domain/http-authentication.js';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import WriteOnlyTokenField from '#lib/components/admin/shared/WriteOnlyTokenField.svelte';
  import HttpSetupProposal from '#lib/components/shared/portable-connectors/HttpSetupProposal.svelte';
  import PortableConfigurationFields from '#lib/components/shared/portable-connectors/PortableConfigurationFields.svelte';
  import PortableHttpDestinationFields from '#lib/components/shared/portable-connectors/PortableHttpDestinationFields.svelte';
  import { httpAuthenticationLabels } from '#lib/components/shared/portable-connectors/http-setup-presentation.js';
  import type { HttpSetupState } from './http-setup-state.svelte.js';

  let { state }: { state: HttpSetupState } = $props();
  const id = $props.id();

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    state.approve();
  }
</script>

<SetupFrame {state}>
  {#if state.proposal}
    <HttpSetupProposal proposal={state.proposal} />
    <form method="post" autocomplete="off" novalidate onsubmit={submit}>
      {#each state.targets as target (target.proposal.target_id)}
        {@const targetId = `${id}-${target.proposal.target_id}`}
        <fieldset>
          <legend>Target: <code>{target.proposal.target_id}</code></legend>
          <p>{target.proposal.description}</p>
          <p class="destination">Proposed: <strong>{target.proposal.origin}</strong> · {httpAuthenticationLabels[target.proposal.authentication_type]}</p>
          {#if target.proposal.action === 'replace'}
            <p><strong>Saving will replace this connection.</strong> Any existing token will be discarded, not reused.</p>
          {/if}
          <div class="fields">
            <PortableHttpDestinationFields id={targetId} origin={target.origin} originInvalid={target.originInvalid}
              tokenHeader={target.proposal.token_header} authenticationType={target.authenticationType} authenticationInvalid={target.authenticationInvalid} disabled={false}
              changeOrigin={target.changeOrigin} changeAuthentication={target.changeAuthentication} />
          </div>
          {#if target.destination}
            <p class="destination">{target.authenticationType === 'none' ? 'Connection destination' : `${httpAuthenticationLabels[target.authenticationType]} destination`}: <strong>{target.destination}</strong></p>
          {/if}
          {#if target.authenticationType !== 'none'}
            <WriteOnlyTokenField id={`${targetId}-token`}
              name={tokenFields[target.authenticationType].name} label={httpAuthenticationLabels[target.authenticationType]} entry="required"
              maxlength={httpTokenMaxLength} error={target.tokenError} readonly={!target.destination}
              draft={{ value: target.token, change: target.changeToken }} />
          {/if}
        </fieldset>
      {/each}
      {#if state.fields.length}
        <PortableConfigurationFields {state} disabled={false} />
      {/if}
      {#if state.notice}<p role="alert">{state.notice}</p>{/if}
      <div class="actions">
        <Button type="submit">{state.targets.length ? 'Save connection' : 'Save settings'}</Button>
        <Button variant="secondary" onclick={state.cancel}>Cancel setup</Button>
      </div>
    </form>
  {/if}
</SetupFrame>

<style>
  form, fieldset, .fields { display: grid; gap: .75rem; min-width: 0; }
  fieldset { margin: 0; padding: 1rem; border: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel); overflow-wrap: anywhere; }
  legend { max-width: 100%; font-weight: 650; }
  p { margin: 0; }
  .fields { align-items: start; }
  .destination { margin: 0; color: var(--admin-muted); font-size: .875rem; overflow-wrap: anywhere; }
  .destination strong { color: var(--admin-ink); }
  .actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: .125rem; }

  @media (min-width: 37rem) {
    .fields { grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); }
  }
</style>
