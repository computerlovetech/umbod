<script lang="ts">
  import { onMount } from 'svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import PublicationStep from '#lib/components/domains/connectors/setup/PublicationStep.svelte';
  import SdkSetupProposal from '#lib/components/domains/connectors/sdk/SdkSetupProposal.svelte';
  import SdkConfigurationFields from '#lib/components/domains/connectors/sdk/SdkConfigurationFields.svelte';
  import type { SetupSession } from './setup-session.svelte.js';

  let { session }: { session: SetupSession } = $props();

  onMount(() => {
    void session.check();
    return session.dispose;
  });

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    void session.save();
  }
</script>

<section aria-label="Connector setup" aria-live="polite">
  {#if session.phase === 'publication' && session.proposal}
    <PublicationStep name={session.proposal.connector_name} connectorId={session.proposal.connector_id}
      revisionId={session.proposal.active_revision_id} status={session.publication}
      onPublish={session.publish} onFinish={session.finish} />
  {:else if session.phase === 'finished'}
    <p role="status">{session.publication === 'published' ? 'Connector published.' : 'Connector settings saved.'}</p>
    {#if session.publication === 'unknown'}<p>Check publication status in Umbod.</p>{/if}
  {:else if session.phase === 'closed'}
    <p role="alert">This setup is no longer current. Request a new review.</p>
  {:else if session.phase === 'loading'}
    <p role="status">Checking setup…</p>
  {:else}
    <h1>Finish connector setup</h1>
    {#if session.proposal}
      <SdkSetupProposal proposal={{
        connectorName: session.proposal.connector_name, connectorId: session.proposal.connector_id,
        revisionId: session.proposal.active_revision_id, hasTargets: session.phase === 'handoff'
      }} />
    {/if}
    {#if session.proposal && (session.phase === 'edit' || session.phase === 'saving')}
      <form method="post" autocomplete="off" novalidate onsubmit={submit}>
        <SdkConfigurationFields state={session} disabled={session.phase === 'saving'} />
        <p>{session.proposal.published ? 'This connector will stay published.' : 'Saving settings does not publish this connector.'}</p>
        <Button type="submit" disabled={session.phase === 'saving'}>{session.phase === 'saving' ? 'Saving…' : 'Save settings'}</Button>
      </form>
    {:else}
      {#if session.phase === 'unconfirmed'}
        <p role="alert">Setup could not be confirmed. Check its status before trying again.</p>
      {:else if session.linkFailed}
        <p role="alert">Could not open secure setup. Select “Open secure setup” to try again.</p>
      {:else}
        <p>Complete this step in Umbod. Keep credentials out of the conversation.</p>
      {/if}
      <div class="actions">
        {#if session.phase === 'handoff'}
          <Button onclick={session.open}>Open secure setup</Button>
        {/if}
        {#if session.request.sdk}
          <Button variant="secondary" onclick={session.check}>Check status</Button>
        {/if}
      </div>
    {/if}
  {/if}
</section>

<style>
  section, form { display: grid; gap: 1rem; min-width: 0; }
  section { max-width: 40rem; margin: auto; padding: 1rem; }
  h1, p { margin: 0; }
  h1 { font-size: 1.125rem; }
  p { color: var(--admin-muted); font-size: .9rem; }
  .actions { display: flex; flex-wrap: wrap; gap: .5rem; }
  [role="alert"] { color: var(--admin-danger); }
</style>
