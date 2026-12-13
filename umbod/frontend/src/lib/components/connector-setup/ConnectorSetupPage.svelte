<script lang="ts">
  import { flushSync, onMount } from 'svelte';
  import { bearerTokenMaxLength } from '#lib/admin/portable-connectors/domain/http-authentication.js';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import WriteOnlyBearerTokenField from '#lib/components/admin/shared/WriteOnlyBearerTokenField.svelte';
  import HttpSetupProposal from '#lib/components/shared/portable-connectors/HttpSetupProposal.svelte';
  import HttpSetupStatus from '#lib/components/shared/portable-connectors/HttpSetupStatus.svelte';
  import PortableConfigurationFields from '#lib/components/shared/portable-connectors/PortableConfigurationFields.svelte';
  import PortableHttpDestinationFields from '#lib/components/shared/portable-connectors/PortableHttpDestinationFields.svelte';
  import type { HttpSetupState } from './http-setup-state.svelte.js';

  let { state }: { state: HttpSetupState } = $props();
  const id = $props.id();

  onMount(() => {
    state.open();
    return state.close;
  });

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    state.approve();
  }

  function clearOnHide(): void {
    flushSync(state.close);
  }

  function resume(event: PageTransitionEvent): void {
    if (event.persisted) state.open();
  }
</script>

<svelte:window onpagehide={clearOnHide} onpageshow={resume} />

<section class="setup admin-page" aria-labelledby={`${id}-heading`}>
  <header>
    <div class="brand"><img src="/umbod-logo.svg" alt="" width="24" height="24" />Umbod</div>
    <h1 class="admin-title" id={`${id}-heading`}>Finish connector setup</h1>
  </header>
  {#if state.status}
    <HttpSetupStatus status={state.status}>
      {#snippet actions()}
        {#if state.status?.kind === 'retry'}
          <Button variant="secondary" onclick={state.checkStatus}>Check status</Button>
        {/if}
      {/snippet}
    </HttpSetupStatus>
  {:else if state.proposal}
    <HttpSetupProposal proposal={state.proposal} />
    <form method="post" autocomplete="off" novalidate onsubmit={submit}>
      <div class="fields">
        <PortableHttpDestinationFields {id} origin={state.origin} originInvalid={state.originInvalid}
          authenticationType={state.authenticationType} authenticationInvalid={state.authenticationInvalid} disabled={false}
          changeOrigin={state.changeOrigin} changeAuthentication={state.changeAuthentication} />
      </div>
      {#if state.destination}
        <p class="destination">{state.authenticationType === 'bearer' ? 'Bearer token destination' : 'Connection destination'}: <strong>{state.destination}</strong></p>
      {/if}
      {#if state.authenticationType === 'bearer'}
        <WriteOnlyBearerTokenField id={`${id}-token`} name="bearer_token" entry="required"
          maxlength={bearerTokenMaxLength} error={state.tokenError} readonly={!state.destination}
          draft={{ value: state.token, change: state.changeToken }} />
      {/if}
      {#if state.fields.length}
        <PortableConfigurationFields {state} disabled={false} />
      {/if}
      {#if state.notice}<p role="alert">{state.notice}</p>{/if}
      <div class="actions">
        <Button type="submit">Save connection</Button>
        <Button variant="secondary" onclick={state.cancel}>Cancel setup</Button>
      </div>
    </form>
  {/if}
</section>

<style>
  .setup { display: grid; gap: 1rem; width: min(100%, 42rem); margin: 0 auto; padding: clamp(1rem, 5vh, 2rem) 1rem; }
  .brand { display: flex; gap: .4rem; align-items: center; margin-bottom: .5rem; color: var(--admin-muted); font-size: .875rem; font-weight: 650; }
  form, .fields { display: grid; gap: .75rem; min-width: 0; }
  .fields { align-items: start; }
  .destination { margin: 0; color: var(--admin-muted); font-size: .875rem; overflow-wrap: anywhere; }
  .destination strong { color: var(--admin-ink); }
  .actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: .125rem; }

  @media (min-width: 37rem) {
    .fields { grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); }
  }
</style>
