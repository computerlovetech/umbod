<script lang="ts">
  import PortableHttpTokenFields from '#lib/components/domains/connectors/portable/PortableHttpTokenFields.svelte';
  import PortableSetupTarget from '#lib/components/domains/connectors/setup/PortableSetupTarget.svelte';
  import { HttpSetupDraft } from './http-setup-draft.js';
  import type { SetupDraft } from './setup-targets.js';

  let { draft }: { draft: SetupDraft } = $props();
  const targets = $derived.by(() => {
    if (!(draft instanceof HttpSetupDraft)) throw new Error('Invalid HTTP setup');
    return draft.targets;
  });
</script>

{#each targets as target (target.proposal.target_id)}
  <PortableSetupTarget target={target.destinationFields} proposal={target.proposal} requirement={target.requirements.authentication}>
    {#snippet children(targetId)}
      <PortableHttpTokenFields id={targetId} draft={target} required readonly={!target.destination} />
    {/snippet}
  </PortableSetupTarget>
{/each}
