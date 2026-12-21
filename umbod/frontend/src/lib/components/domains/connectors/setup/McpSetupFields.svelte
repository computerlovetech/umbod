<script lang="ts">
  import ConfigurationField from '#lib/components/primitives/fields/ConfigurationField.svelte';

  let { details, endpointLocked, onEndpointInput }: {
    details: Readonly<{
      display_name: string;
      tool_name_prefix: string;
      capability_description: string;
      public_path: string;
      endpoint_url: string;
    }>;
    endpointLocked: boolean;
    onEndpointInput?: (event: Event) => void;
  } = $props();

  const id = $props.id();
</script>

<ConfigurationField id={`${id}-name`} name="display_name" label="Display name" value={details.display_name} required />
<ConfigurationField id={`${id}-prefix`} name="tool_name_prefix" label="Tool name prefix" value={details.tool_name_prefix} required />
<ConfigurationField id={`${id}-description`} name="capability_description" label="Default capability description" value={details.capability_description} maxlength={300} required />
<ConfigurationField id={`${id}-path`} name="public_path" label="Dedicated MCP path" placeholder="/mcp/proxies/calendar" value={details.public_path} required />
<ConfigurationField id={`${id}-endpoint`} name="endpoint_url" type="url" label="Downstream endpoint" value={details.endpoint_url} readonly={endpointLocked} oninput={onEndpointInput} required />
