<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { ToolParameter, ToolOutputSchemaState } from '#lib/components/domains/tools/presentation.js';
  import ToolCardLayout from '#lib/components/domains/tools/ToolCard.svelte';
  import ToolDescription from '#lib/components/domains/tools/ToolDescription.svelte';
  import ToolParameterDetails from '#lib/components/domains/tools/ToolParameterDetails.svelte';
  import ToolOutputSchemaDetails from '#lib/components/domains/tools/ToolOutputSchemaDetails.svelte';

  let { title, name, description: descriptionText, parameters: toolParameters, inputSchema, outputSchema: toolOutputSchema = { status: 'not-declared' }, controls, details }: {
    title: string;
    name: string;
    description: string;
    parameters: ToolParameter[];
    inputSchema?: Record<string, unknown>;
    outputSchema?: ToolOutputSchemaState;
    controls?: Snippet;
    details?: Snippet;
  } = $props();
</script>

<ToolCardLayout {title} {name} {controls}>
  {#snippet description()}
    {@render details?.()}
    <ToolDescription description={descriptionText} />
  {/snippet}
  {#snippet parameters()}
    <ToolParameterDetails parameters={toolParameters} {inputSchema} />
  {/snippet}
  {#snippet outputSchema()}
    <ToolOutputSchemaDetails outputSchema={toolOutputSchema} />
  {/snippet}
</ToolCardLayout>
