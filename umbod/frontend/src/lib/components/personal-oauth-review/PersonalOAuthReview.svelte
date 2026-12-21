<script lang="ts">
  import { flushSync, untrack } from 'svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import Checkbox from '#lib/components/shared/Checkbox.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import McpSetupFields from '#lib/components/domains/connectors/setup/McpSetupFields.svelte';
  import PolicyFields from '../admin/personal-mcp-servers/PolicyFields.svelte';
  import { captureInvalidSubmission } from '../admin/personal-mcp-servers/form-validation.js';
  import type { PersonalReviewState } from './create-review-state.js';
  import type { Reference } from './domain/review.js';

  let { setupId, mechanism, state }: Reference & { state: PersonalReviewState } = $props();

  $effect(() => {
    const reference = { setupId, mechanism };
    const review = state;
    untrack(() => review.open(reference));
    return review.close;
  });

  function resume(event: PageTransitionEvent): void {
    if (event.persisted) state.open({ setupId, mechanism });
  }

  function save(event: MouseEvent & { currentTarget: HTMLButtonElement }): void {
    if (event.currentTarget.form?.reportValidity()) void state.decide('save');
  }
</script>

<svelte:window onpagehide={() => flushSync(state.close)} onpageshow={resume} />

<section>
  <header>
    <p>Umbod · Administration</p>
    <h1>{state.connector ? 'Connector saved' : state.form?.replacement ? 'Review personal OAuth changes' : 'Set up personal OAuth'}</h1>
    {#if state.connector}<code><bdi>{state.connector}</bdi></code>{/if}
  </header>
  {#if state.form}
    {@const form = state.form}
    {@const discovery = form.discovery}
    <form method="post" onsubmit={(event): void => event.preventDefault()} autocomplete="off" {@attach captureInvalidSubmission(form.clear)}>
      {#if form.details}
        <fieldset oninput={(event): void => {
          if (event.target instanceof HTMLInputElement) form.edit(event.target.name, event.target.value);
        }}>
          <legend>New MCP connector</legend>
          <McpSetupFields details={form.details} endpointLocked={false} />
        </fieldset>
      {:else}
        <div>
          <h2><bdi>{form.review.display_name}</bdi></h2>
          <p>Connector: <code><bdi>{form.review.connector_id}</bdi></code></p>
          <p>Endpoint: <code><bdi>{form.endpoint}</bdi></code></p>
        </div>
      {/if}
      {#each form.summaries as { title, client, requested_scopes } (title)}
        <aside>
          <h2>{title}</h2>
          <p>Client: {client?.kind.replaceAll('_', ' ') ?? (form.replacement ? 'Unchanged' : 'Not specified')}</p>
          {#if client && 'client_id' in client}<p>Client ID: <code><bdi>{client.client_id}</bdi></code></p>{/if}
          {#if client && 'token_endpoint_auth_method' in client}<p>Method: {client.token_endpoint_auth_method}</p>{/if}
          {#if client && 'approved_issuers' in client}
            <p>Issuer: <code><bdi>{client.approved_issuers?.[0] ?? 'None'}</bdi></code></p>
          {:else if client && 'issuer_url' in client}
            <p>Issuer: <code><bdi>{client.issuer_url}</bdi></code></p>
          {/if}
          <p>Scopes: <code><bdi>{requested_scopes ? requested_scopes.join(' ') || 'None' : form.replacement ? 'Unchanged' : 'Not specified'}</bdi></code></p>
        </aside>
      {/each}
      <div class="discovery">
        <h2>Provider settings</h2>
        {#if discovery.issuers.length}
          <Select id="review-provider" label="OAuth issuer" options={discovery.issuerOptions} value={discovery.selectedIssuer} onchange={form.discover} />
        {/if}
        {#if discovery.pending}
          <p role="status">Discovering OAuth settings…</p>
        {:else if discovery.result}
          {@const hint = discovery.result}
          <p>Issuer: <code><bdi>{hint.issuer_url}</bdi></code></p>
          <p>{discovery.scopeSource}: <code><bdi>{hint.available_scopes.join(' ') || 'None reported'}</bdi></code></p>
          <p>Automatic registration: {hint.automatic_client.kind.replaceAll('_', ' ')}
            {#if hint.automatic_client.kind === 'dynamic_confidential'} · {hint.automatic_client.token_endpoint_auth_method}{/if}
          </p>
          {#if form.mismatch}
            <p role="alert">Your issuer differs from the discovered issuer.</p>
            <Button variant="secondary" onclick={() => form.policy.set('issuer', hint.issuer_url)}>Use discovered issuer</Button>
          {/if}
        {:else if discovery.failed}
          <p role="alert">{discovery.failureMessage}</p>
        {:else if !discovery.issuers.length}
          <p>Manual configuration · No provider settings verified.</p>
        {/if}
        <Button variant="secondary" disabled={!form.endpoint || discovery.pending} onclick={() => form.discover()}>Discover OAuth settings</Button>
      </div>
      <fieldset disabled={discovery.pending}>
        <legend>Final authentication</legend>
        <PolicyFields explicit form={form.policy} idPrefix="review" onClientSelection={form.selectKind} />
        {#if form.unsupportedAutomatic}<p role="alert">Automatic registration is unavailable. Use an existing client instead.</p>{/if}
        {#if form.replacement}
          <p>Unchanged non-confidential settings preserve publication and existing connections.</p>
        {:else}
          <Checkbox id="accept-issuer" label={`I trust this issuer: ${form.policy.issuer}`} checked={form.accepted} disabled={!form.canAccept}
            onchange={(event: Event): void => form.accept((event.currentTarget as HTMLInputElement).checked)} />
        {/if}
        <Checkbox id="confirm-policy" label={form.replacement
          ? `I confirm the final OAuth client, issuer and scopes. ${form.trustsAdvertisedIssuer ? 'By leaving the issuer blank, I trust the single issuer advertised by this endpoint. ' : ''}Replacement unpublishes this connector and all connected users must sign in again.`
          : 'I confirm the personal OAuth client and requested scopes'}
          checked={form.confirmed} disabled={form.replacement ? !form.canAccept : !form.accepted}
          onchange={(event: Event): void => form.confirm((event.currentTarget as HTMLInputElement).checked)} />
      </fieldset>
      <p>Expires <time datetime={form.review.expires_at}>{new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'long' }).format(Date.parse(form.review.expires_at))}</time></p>
      {#if state.message}<p role="alert">{state.message}</p>{/if}
      <footer>
        <Button variant="secondary" onclick={() => state.decide('cancel')}>Cancel setup</Button>
        <Button type="button" onclick={save} disabled={!form.canSave}>{form.replacement ? 'Save OAuth settings' : 'Save unpublished connector'}</Button>
      </footer>
    </form>
  {:else}
    <p role="status">{state.message}</p>
    {#if state.canCheck}<Button variant="secondary" onclick={state.check}>Check status</Button>{/if}
  {/if}
</section>

<style>
  section, form, fieldset, aside, .discovery { display: grid; min-width: 0; gap: .875rem; }
  section {
    box-sizing: border-box;
    width: min(100%, 38rem);
    padding: clamp(1rem, 5vw, 2rem);
    margin: auto;
    overflow-wrap: anywhere;
  }
  form { gap: 1.5rem; }
  h1, h2, p, fieldset { margin: 0; }
  h1 { font-size: clamp(1.4rem, 5vw, 1.85rem); letter-spacing: -.025em; }
  h2, legend { font-size: 1.05rem; font-weight: 650; }
  legend { margin-bottom: .875rem; padding: 0; }
  fieldset { border: 0; padding: 0; }
  aside, [role="status"] { padding: 1rem; border-radius: var(--admin-radius); background: var(--admin-soft); }
  aside { gap: .375rem; }
  p { color: var(--admin-muted); font-size: .9rem; }
  [role="alert"] { color: var(--admin-danger); }
  code { color: var(--admin-ink); }
  footer { display: flex; justify-content: space-between; gap: .75rem; flex-wrap: wrap; }
</style>
