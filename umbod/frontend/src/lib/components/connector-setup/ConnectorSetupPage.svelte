<script lang="ts">
  import PublicationStep from '#lib/components/domains/connectors/setup/PublicationStep.svelte';
  import SetupFrame from './SetupFrame.svelte';
  import PortableHttpTokenFields from '#lib/components/domains/connectors/portable/PortableHttpTokenFields.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import HttpSetupProposal from '#lib/components/domains/connectors/portable/HttpSetupProposal.svelte';
  import PortableConfigurationFields from '#lib/components/domains/connectors/portable/PortableConfigurationFields.svelte';
  import PortableSetupTarget from '#lib/components/domains/connectors/setup/PortableSetupTarget.svelte';
  import type { HttpSetupState } from './http-setup-state.svelte.js';

  let { state }: { state: HttpSetupState } = $props();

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
    <HttpSetupProposal proposal={state.proposal} />
    <form method="post" autocomplete="off" novalidate onsubmit={submit}>
      {#each state.targets as target (target.proposal.target_id)}
        <PortableSetupTarget target={target.destinationFields} proposal={target.proposal} requirement={target.requirements.authentication}>
          {#snippet children(targetId)}
            <PortableHttpTokenFields id={targetId} draft={target} required readonly={!target.destination} />
          {/snippet}
        </PortableSetupTarget>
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
  form { display: grid; gap: .75rem; min-width: 0; }
  p { margin: 0; }
  .actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: .125rem; }
</style>
