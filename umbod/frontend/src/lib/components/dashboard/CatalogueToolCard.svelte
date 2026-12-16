<script lang="ts">
  import type { CatalogueCapability } from '#lib/dashboard/domain/schemas.js';
  import { mapJsonSchemaToToolParameters } from '#lib/components/domains/tools/json-schema-tool-parameters.js';
  import ToolCard from '#lib/components/domains/tools/ToolCard.svelte';
  import ToolDescription from '#lib/components/domains/tools/ToolDescription.svelte';
  import ToolParameterDetails from '#lib/components/domains/tools/ToolParameterDetails.svelte';
  import ToolOutputSchemaDetails from '#lib/components/domains/tools/ToolOutputSchemaDetails.svelte';

  let { capability }: { capability: Extract<CatalogueCapability, { kind: 'tool' }> } = $props();
</script>

<ToolCard title={capability.name} name={capability.key}>
  {#snippet description()}
    <ToolDescription description={capability.description} />
  {/snippet}
  {#snippet parameters()}
    <ToolParameterDetails parameters={mapJsonSchemaToToolParameters(capability.input_schema)} inputSchema={capability.input_schema} />
  {/snippet}
  {#snippet outputSchema()}
    <ToolOutputSchemaDetails outputSchema={capability.output_schema.status === 'present' ? { status: 'available', schema: capability.output_schema.schema } : { status: 'not-declared' }} />
  {/snippet}
</ToolCard>
