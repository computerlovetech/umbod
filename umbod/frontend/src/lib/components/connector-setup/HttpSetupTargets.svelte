<script lang="ts">
  import SdkHttpTokenFields from '#lib/components/domains/connectors/sdk/SdkHttpTokenFields.svelte';
  import SdkSetupTarget from '#lib/components/domains/connectors/setup/SdkSetupTarget.svelte';
  import { HttpSetupDraft } from './http-setup-draft.js';
  import type { SetupDraft } from './setup-targets.js';

  let { draft }: { draft: SetupDraft } = $props();
  const targets = $derived.by(() => {
    if (!(draft instanceof HttpSetupDraft)) throw new Error('Invalid HTTP setup');
    return draft.targets;
  });
</script>

{#each targets as target (target.proposal.target_id)}
  <SdkSetupTarget target={target.destinationFields} proposal={target.proposal} requirement={target.requirements.authentication}>
    {#snippet children(targetId)}
      <SdkHttpTokenFields id={targetId} draft={target} required readonly={!target.destination} />
    {/snippet}
  </SdkSetupTarget>
{/each}
