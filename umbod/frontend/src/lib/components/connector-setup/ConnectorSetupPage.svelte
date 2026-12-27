<script lang="ts">
  import PublicationStep from '#lib/components/domains/connectors/setup/PublicationStep.svelte';
  import SetupFrame from './SetupFrame.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import SdkSetupProposal from '#lib/components/domains/connectors/sdk/SdkSetupProposal.svelte';
  import SdkConfigurationFields from '#lib/components/domains/connectors/sdk/SdkConfigurationFields.svelte';
  import type { SdkSetupState } from './sdk-setup-state.svelte.js';

  let { state }: { state: SdkSetupState } = $props();

  function submit(event: SubmitEvent): void {
    event.preventDefault();
    state.approve();
  }
</script>

<SetupFrame {state}>
  {#if state.publication}
    <PublicationStep name={state.publication.name} connectorId={state.publication.connectorId}
      revisionId={state.publication.revisionId} status={state.publication.status}
      onPublish={state.publish} onFinish={state.finish} />
  {:else if state.proposal}
    <SdkSetupProposal proposal={state.proposal} />
    {#if state.published}<p>This connector will stay published.</p>{/if}
    <form method="post" autocomplete="off" novalidate onsubmit={submit}>
      {#each state.targets as target (target.kind)}
        <target.View draft={target.draft} />
      {/each}
      {#if state.fields.length}
        <SdkConfigurationFields {state} disabled={false} />
      {/if}
      {#if state.notice}<p role="alert">{state.notice}</p>{/if}
      <div class="actions">
        <Button type="submit">{state.proposal.hasTargets ? 'Save connection' : 'Save settings'}</Button>
        <Button variant="secondary" onclick={state.cancel}>Cancel setup</Button>
      </div>
    </form>
  {/if}
</SetupFrame>

<style>
  form { display: grid; gap: .75rem; min-width: 0; }
  p { margin: 0; }
  .actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: .125rem; }
</style>
