<script lang="ts">
  import { onMount } from 'svelte';
  import Checkbox from '#lib/components/shared/Checkbox.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import ConfigurationField from '#lib/components/primitives/fields/ConfigurationField.svelte';
  import McpSetupFields from '#lib/components/domains/connectors/setup/McpSetupFields.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import { authenticationLabel, setupMessages } from '../admin/downstream-mcp-connectors/mcp-handoff.js';
  import type { McpSetupReviewState } from './mcp-setup-review-state.svelte.js';

  let { state }: { state: McpSetupReviewState } = $props();

  const id = $props.id();
  const actions = {
    preserve: 'Keep current credentials',
    replace: 'Use a new token',
    remove: 'Remove credentials'
  };

  const headers = [
    { value: 'bearer', label: 'Authorization: Bearer' },
    { value: 'basic', label: 'Authorization: Basic' },
    { value: 'custom', label: 'Custom header' }
  ];
  let form: HTMLFormElement;

  function clearToken(node: HTMLFormElement = form): void {
    const token = node.elements.namedItem('bearer_token');
    if (token instanceof HTMLInputElement) token.value = '';
  }

  function edit(change: (value: string) => void, value: string): void {
    clearToken();
    change(value);
  }

  function endpointChanged(event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) edit(state.changeEndpoint, event.currentTarget.value);
  }

  function customHeaderChanged(event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) {
      clearToken();
      state.changeHeader('custom', event.currentTarget.value);
    }
  }

  function clearOnRemoval(node: HTMLFormElement): () => void {
    form = node;
    return (): void => clearToken(node);
  }

  function submit(event: SubmitEvent & { currentTarget: HTMLFormElement }): void {
    event.preventDefault();
    if (state.draft) {
      clearToken();
      void state.reprepare();
      return;
    }
    const data = new FormData(event.currentTarget);
    const consent = form.elements.namedItem('confirm_loss');
    if (consent instanceof HTMLInputElement) consent.checked = false;
    clearToken();
    void state.approve(data);
  }

  onMount(() => {
    void state.load();
    return state.dispose;
  });
</script>

<section class="setup admin-page">
  <h1 class="admin-title">{state.proposal ? 'Review MCP connector changes' : 'Finish MCP connector setup'}</h1>
  {#if state.failed}
    <p role="alert">Could not confirm setup. Check status and administrator access before trying again.</p>
    <Button variant="secondary" onclick={state.load}>Check status</Button>
  {:else if state.review?.status === 'needs_attention'}
    <p role="status">{setupMessages[state.review.reason]}</p>
  {:else if state.proposal && state.settings}
    {@const proposal = state.proposal}
    {@const settings = state.settings}
    {@const current = proposal.current_authentication}
    <form method="post" {@attach clearOnRemoval} onsubmit={submit}>
      <fieldset disabled={state.busy}>
        <legend>Connector: <bdi>{proposal.connector_id}</bdi></legend>
        <McpSetupFields details={{ ...proposal, endpoint_url: settings.endpoint_url }} endpointLocked={state.endpointLocked} onEndpointInput={endpointChanged} />
        {#if current.auth_type === 'oauth'}
          <p>Shared OAuth can only be kept at the current endpoint.</p>
        {:else}
          <Select label="Authentication" value={settings.credential_action}
            options={[
              { value: 'preserve', label: current.auth_type === 'none' ? 'No credentials' : actions.preserve },
              { value: 'replace', label: actions.replace },
              ...(current.auth_type === 'static_bearer' ? [{ value: 'remove', label: actions.remove }] : [])
            ]}
            onchange={(value: string) => edit(state.changeAction, value)} />
        {/if}
        {#if settings.credential_action === 'replace' && settings.authentication.auth_type === 'static_bearer'}
          <Select label="Token header" options={headers} value={settings.authentication.header_type} onchange={(value: string) => edit(state.changeHeader, value)} />
          {#if settings.authentication.header_type === 'custom'}
            <ConfigurationField id={`${id}-header`} name="custom_header_name" label="Custom header name" value={settings.authentication.custom_header_name} oninput={customHeaderChanged} maxlength={128} required />
          {/if}
        {/if}
        {#if !state.draft}
          <div role="status">
            <p>Destination: <strong><bdi>{proposal.endpoint_url}</bdi></strong></p>
            <p>Authentication: <strong><bdi>{authenticationLabel(proposal.authentication)}</bdi></strong></p>
            <p>Credentials: {actions[proposal.credential_action]} ({proposal.credential_configured ? 'currently configured' : 'not configured'})</p>
          </div>
          {#if proposal.credential_action === 'replace'}
            <ConfigurationField id={`${id}-token`} name="bearer_token" label="New token" type="password" autocomplete="new-password" required />
          {/if}
          {#if state.requiresConsent}
            <div class="warning">
              <Checkbox id={`${id}-confirm`} name="confirm_loss" required checked={state.confirmed}
                label={proposal.credential_action === 'remove' ? 'Permanently delete the saved credentials' : 'Permanently overwrite the saved credentials'}
                onchange={(event: Event & { currentTarget: HTMLInputElement }) => state.confirm(event.currentTarget.checked)} />
            </div>
          {/if}
        {/if}
        <p class="warning">Changing the endpoint, authentication or credentials unpublishes this connector. Review discovered tools before publishing again.</p>
        {#if state.error}<p role="alert">{state.error}</p>{/if}
        <div class="actions">
          <Button type="button" variant="secondary" onclick={() => { clearToken(); void state.cancel(); }}>Cancel setup</Button>
          {#if state.draft}
            <Button type="submit" formnovalidate>Review changes</Button>
          {:else}
            <Button type="submit" disabled={state.requiresConsent && !state.confirmed}>Approve changes</Button>
          {/if}
        </div>
      </fieldset>
    </form>
  {:else}
    <p role="status">Checking setup…</p>
  {/if}
</section>

<style>
  .setup { display: grid; gap: 1rem; width: min(100%, 42rem); margin: 0 auto; padding: clamp(1rem, 5vh, 2rem) 1rem; }
  form, fieldset { min-width: 0; }
  fieldset { display: grid; gap: 1rem; border: 0; padding: 0; margin: 0; overflow-wrap: anywhere; }
  legend { margin-bottom: 1rem; }
  .actions { display: flex; flex-wrap: wrap; justify-content: space-between; gap: .75rem; }
  .warning { background: var(--admin-warning-bg); color: var(--admin-warning-text); padding: .75rem; border-radius: var(--admin-radius); }
</style>
