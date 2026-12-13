<script lang="ts">
  import { onMount } from 'svelte';
  import AdminConfigurationField from '#lib/components/admin/shared/AdminConfigurationField.svelte';
  import Button from '#lib/components/admin/shared/Button.svelte';
  import { authenticationLabel, setupMessages } from '../admin/downstream-mcp-connectors/mcp-handoff.js';
  import type { McpSetupReviewState } from './mcp-setup-review-state.svelte.js';

  let { state }: { state: McpSetupReviewState } = $props();

  const actions = {
    preserve: 'Keep current credentials',
    replace: 'Use a new token',
    remove: 'Remove credentials'
  };

  function clearToken(form: HTMLFormElement): void {
    const token = form.elements.namedItem('bearer_token');
    if (token instanceof HTMLInputElement) token.value = '';
  }

  function endpointChanged(event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement && event.currentTarget.form) clearToken(event.currentTarget.form);
  }

  function submit(event: SubmitEvent & { currentTarget: HTMLFormElement }): void {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    clearToken(event.currentTarget);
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
    <p role="alert">Could not verify this setup request. Check the link and your administrator access.</p>
    <Button variant="secondary" onclick={state.load}>Check status</Button>
  {:else if state.review?.status === 'needs_attention'}
    <p role="status">{setupMessages[state.review.reason]}</p>
  {:else if state.proposal}
    {@const proposal = state.proposal}
    <form method="post" onsubmit={submit}>
      <fieldset disabled={state.busy}>
        <legend>Connector: <bdi>{proposal.connector_id}</bdi></legend>
        <AdminConfigurationField id="mcp-name" name="display_name" label="Display name" value={proposal.display_name} required />
        <AdminConfigurationField id="mcp-prefix" name="tool_name_prefix" label="Tool name prefix" value={proposal.tool_name_prefix} required />
        <AdminConfigurationField id="mcp-description" name="capability_description" label="Default capability description" value={proposal.capability_description} maxlength={300} required />
        <AdminConfigurationField id="mcp-path" name="public_path" label="Dedicated MCP path" value={proposal.public_path} required />
        <AdminConfigurationField id="mcp-endpoint" name="endpoint_url" type="url" label="Downstream endpoint" value={proposal.endpoint_url} readonly={state.endpointLocked} oninput={endpointChanged} required />
        <div>
          <p>Authentication: <strong><bdi>{authenticationLabel(proposal.authentication)}</bdi></strong></p>
          <p>Credentials: {actions[proposal.credential_action]} ({proposal.credential_configured ? 'currently configured' : 'not configured'})</p>
        </div>
        {#if proposal.credential_action === 'replace'}
          <AdminConfigurationField id="mcp-token" name="bearer_token" label="New token" type="password" autocomplete="new-password" required />
        {/if}
        <p class="warning">Changing the endpoint, authentication or credentials unpublishes this connector. Run discovery again before publishing.</p>
        {#if state.error}<p role="alert">{state.error}</p>{/if}
        <div class="actions">
          <Button type="button" variant="secondary" onclick={state.cancel}>Cancel setup</Button>
          <Button type="submit">Approve changes</Button>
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
