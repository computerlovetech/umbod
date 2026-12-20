<script lang="ts">
  import { fromAction } from 'svelte/attachments';
  import { browserSubmit, type BrowserSubmitFunction as SubmitFunction } from '#lib/admin/operations/browser-submit.js';
  import { selectConnectionEdits } from '#lib/admin/operations/downstream-mcp-connectors.js';
  import type { DownstreamMcpConnector } from '#lib/admin/downstream-mcp-connectors.js';
  import ConfigurationField from '#lib/components/primitives/fields/ConfigurationField.svelte';
  import SetupProgress from '../shared/SetupProgress.svelte';
  import { connectorSetupSteps } from '../connectors/connector-setup-steps.js';
  import ModalShell from '#lib/components/shared/ModalShell.svelte';
  import Form from '#lib/components/admin/shared/Form.svelte';
  import LoadingButton from '#lib/components/primitives/buttons/LoadingButton.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import type { SelectOption } from '#lib/components/primitives/selection/select-state.svelte.js';
  import type { DownstreamMcpCreateValues, DownstreamMcpWorkspaceState } from './downstream-mcp-workspace-state.svelte';
  import { useToast } from '#lib/components/feedback/index.js';

  let { state, connector, message, values }: { state: DownstreamMcpWorkspaceState; connector?: DownstreamMcpConnector; message?: string; values?: DownstreamMcpCreateValues } = $props();
  const steps = connectorSetupSteps('mcp', true);
  const configuring = $derived(state.modal === 'configure');
  const guidedDraft = $derived(configuring ? undefined : state.createDraft);
  const toast = useToast();
  const fieldPrefix = $derived(`downstream-mcp-${configuring ? 'configure' : 'create'}`);
  const authenticationOptions: SelectOption[] = [
    { value: 'none', label: 'None' },
    { value: 'static_bearer', label: 'Static token' }
  ];
  const headerTypeOptions: SelectOption[] = [
    { value: 'bearer', label: 'Bearer' },
    { value: 'basic', label: 'Basic' },
    { value: 'custom', label: 'Custom header' }
  ];

  function isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
  }

  function clearToken(form: HTMLFormElement): void {
    const field = form.elements.namedItem('bearerToken');
    if (field instanceof HTMLInputElement) field.value = '';
  }

  function endpointChanged(event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement && event.currentTarget.form) clearToken(event.currentTarget.form);
  }

  const submit: SubmitFunction = async ({ onComplete, formData, formElement, cancel }) => {
    if (configuring && connector) selectConnectionEdits(formData, connector);
    clearToken(formElement);
    onComplete(state.finishSubmit);
    state.beginSubmit();
    const handoff = guidedDraft?.handoff;
    if (handoff) {
      if (!await handoff.current()) return cancel();
      formData.set('mcpSetupId', handoff.id);
    }
    const wasConfiguring = configuring;
    return async ({ result, update }) => {
      try {
        if (result.type === 'error') {
          state.failSubmit(result.status === 403
            ? 'The server rejected this request (403). Check that the site origin matches the address in your browser and that you have administrator access.'
            : 'The server could not save this connector. Please try again.');
          return;
        }
        if (result.type === 'failure') {
          if (!isRecord(result.data) || !['invalid', 'failed', 'network', 'stale', 'conflict', 'authentication'].includes(String(result.data.status)) || typeof result.data.message !== 'string') {
            state.failSubmit('The server returned an unexpected response. Please try again.');
            return;
          }
          if (guidedDraft) {
            state.failSubmit(result.data.message);
            return;
          }
          if (result.data.status === 'failed' || result.data.status === 'network') toast.error(result.data.message);
        }
        if (result.type === 'redirect') state.close();
        await update();
        if (result.type === 'redirect') toast.success(wasConfiguring ? 'Connector configuration saved' : 'MCP proxy connector added');
      } catch {
        state.failSubmit('Unable to complete the save. Please try again.');
      } finally {
        state.finishSubmit();
      }
    };
  };

  const enhance = fromAction(browserSubmit, () => submit);
</script>

<svelte:window onkeydown={state.handleKeydown} />
{#if state.modal === 'create' || state.modal === 'configure'}
  <ModalShell title={configuring ? 'Configure MCP proxy connector' : 'Add MCP proxy connector'} titleId={`${fieldPrefix}-title`} close={state.close}>
    <Form method="POST" operation={configuring ? 'configure' : 'create'} {enhance}>
      {#snippet fields()}
        {#if guidedDraft}<SetupProgress {steps} current={steps.length} />{/if}
        {#if configuring}<input type="hidden" name="connectorId" value={connector?.connector_id ?? ''} />{/if}
        <ConfigurationField id={`${fieldPrefix}-display-name`} name="displayName" label="Display name" value={connector?.display_name ?? values?.displayName ?? state.createDraft?.displayName ?? ''} oninput={configuring ? undefined : state.updateDisplayName} required />
        <ConfigurationField id={`${fieldPrefix}-tool-name-prefix`} name="toolNamePrefix" label="Tool name prefix" value={values?.toolNamePrefix ?? state.toolNamePrefix} oninput={state.updateToolNamePrefix} required />
        <ConfigurationField id={`${fieldPrefix}-capability-description`} name="capabilityDescription" label="Default capability description" value={connector?.capability_description ?? values?.capabilityDescription ?? state.createDraft?.description ?? ''} helperText="Describes this connector to agents. You can customize the agent-facing description after creation." required />
        {#if guidedDraft}
          <input type="hidden" name="endpointUrl" value={guidedDraft.endpointUrl} />
        {:else}
          <ConfigurationField id={`${fieldPrefix}-endpoint`} name="endpointUrl" label="Downstream endpoint" type="url" value={connector?.endpoint_url ?? values?.endpointUrl ?? ''} placeholder="https://mcp.example.com/mcp" oninput={endpointChanged} required />
        {/if}
        <p class="endpoint-help"><strong>Shared endpoint:</strong> After discovery, enable and publish tools to make them available on <code>/mcp</code>, namespaced with tools from other connectors.</p>
        <div class="path-field">
          <label for={`${fieldPrefix}-public-path`}>Dedicated MCP path (additional)</label>
          <div class:invalid={Boolean(message)} class="path-input">
            <span aria-hidden="true">/mcp/proxies/</span>
            <input
              id={`${fieldPrefix}-public-path`}
              name="publicPath"
              value={configuring ? connector?.public_path.slice('/mcp/proxies/'.length) ?? '' : state.createPublicPath}
              oninput={configuring ? undefined : state.updatePublicPath}
              pattern="[a-z0-9][a-z0-9-]&#123;0,62&#125;"
              maxlength="63"
              required
              readonly={configuring}
              aria-describedby={`${fieldPrefix}-path-helper${message ? ` ${fieldPrefix}-error` : ''}`}
              aria-invalid={Boolean(message) || undefined}
            />
          </div>
          <p class="helper" id={`${fieldPrefix}-path-helper`}>Enter only the connector-specific suffix. Enabled tools can still be published on the shared <code>/mcp</code> endpoint.</p>
        </div>
        {#if !guidedDraft}
          <Select id={`${fieldPrefix}-authentication`} label="Authentication" accessibleName="Authentication" options={authenticationOptions} value={state.authMode} onchange={state.setAuthMode} />
        {/if}
        <input type="hidden" name="authMode" value={state.authMode} />
        {#if state.authMode === 'static_bearer'}
          <Select id={`${fieldPrefix}-header-type`} label="Header type" accessibleName="Header type" options={headerTypeOptions} value={state.headerType} onchange={state.setHeaderType} />
          <input type="hidden" name="headerType" value={state.headerType} />
          {#if state.headerType === 'custom'}
            <ConfigurationField id={`${fieldPrefix}-custom-header-name`} name="customHeaderName" label="Custom header name" value={state.customHeaderName} oninput={state.updateCustomHeaderName} required />
          {/if}
          {#if guidedDraft}<p class="helper">Token destination: <code>{guidedDraft.endpointUrl}</code></p>{/if}
          {#key `${state.headerType}:${state.customHeaderName}`}
            <ConfigurationField id={`${fieldPrefix}-bearer-token`} name="bearerToken" label="Token" type="password" autocomplete="new-password" required configuredSecret={configuring && Boolean(connector?.credential_configured)} />
          {/key}
        {/if}
        {#if configuring}<p class="warning">Changing the endpoint, authentication or credentials unpublishes this connector. Review discovered tools before publishing again. The dedicated MCP path is immutable and remains additional to the shared <code>/mcp</code> endpoint.</p>{/if}
        {#if message}<p class="error" id={`${fieldPrefix}-error`} role="alert">{message}</p>{/if}
        {#if state.submitError}<p class="error" role="alert">{state.submitError}</p>{/if}
      {/snippet}
      {#snippet actions()}
        {#if guidedDraft}
          <div class="back-action"><LoadingButton label="Back" loading={false} disabled={state.submitting} variant="quiet" onclick={state.returnToAccess} /></div>
        {:else}
          <LoadingButton label="Cancel" loading={false} variant="secondary" onclick={state.close} />
        {/if}
        <LoadingButton type="submit" label="Save connector" loadingLabel="Saving…" loading={state.submitting} />
      {/snippet}
    </Form>
  </ModalShell>
{/if}

<style>
  .back-action { margin-inline-end: auto; }
  .endpoint-help { color: var(--admin-muted); font-size: 12px; margin: 0; }
  .endpoint-help code { color: var(--admin-ink); }
  .path-field { display: grid; gap: 7px; }
  .path-field label { color: var(--admin-ink); font-size: 13px; font-weight: 650; line-height: 1.4; }
  .path-input { align-items: stretch; background: var(--admin-panel); border: 1px solid var(--admin-border-strong); border-radius: 8px; display: flex; overflow: hidden; }
  .path-input:focus-within { border-color: var(--admin-accent); outline: 3px solid var(--admin-focus); }
  .path-input.invalid { border-color: var(--admin-danger-text); }
  .path-input span { align-items: center; background: var(--admin-soft); border-right: 1px solid var(--admin-border-strong); color: var(--admin-muted); display: flex; font-size: 14px; padding: 9px 10px; white-space: nowrap; }
  .path-input input { background: var(--admin-panel); border: 0; color: var(--admin-ink); flex: 1; font: inherit; font-size: 14px; line-height: 1.4; min-width: 0; padding: 9px 10px; }
  .path-input input:focus { outline: 0; }
  .path-input input:read-only { background: var(--admin-soft); color: var(--admin-muted); }
  .helper { color: var(--admin-muted); font-size: 13px; line-height: 1.5; margin: 0; }
  .warning { background: var(--admin-warning-bg); border: 1px solid var(--admin-warning-border); border-radius: var(--admin-radius); color: var(--admin-warning-text); font-size: 13px; line-height: 1.5; margin: 0; padding: .75rem; }
  .error { background: var(--admin-danger-bg); border: 1px solid var(--admin-danger-border); border-radius: var(--admin-radius); color: var(--admin-danger-text); font-size: 13px; line-height: 1.5; margin: 0; padding: .75rem; }
  code { font-family: var(--admin-mono); overflow-wrap: anywhere; }
</style>
