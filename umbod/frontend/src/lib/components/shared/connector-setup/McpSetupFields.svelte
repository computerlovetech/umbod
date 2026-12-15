<script lang="ts">
  import AdminConfigurationField from '../../admin/shared/AdminConfigurationField.svelte';

  let { details, endpointLocked, onEndpointInput }: {
    details: Readonly<{
      display_name: string;
      tool_name_prefix: string;
      capability_description: string;
      public_path: string;
      endpoint_url: string;
    }>;
    endpointLocked: boolean;
    onEndpointInput: (event: Event) => void;
  } = $props();

  const id = $props.id();
</script>

<AdminConfigurationField id={`${id}-name`} name="display_name" label="Display name" value={details.display_name} required />
<AdminConfigurationField id={`${id}-prefix`} name="tool_name_prefix" label="Tool name prefix" value={details.tool_name_prefix} required />
<AdminConfigurationField id={`${id}-description`} name="capability_description" label="Default capability description" value={details.capability_description} maxlength={300} required />
<AdminConfigurationField id={`${id}-path`} name="public_path" label="Dedicated MCP path" value={details.public_path} required />
<AdminConfigurationField id={`${id}-endpoint`} name="endpoint_url" type="url" label="Downstream endpoint" value={details.endpoint_url} readonly={endpointLocked} oninput={onEndpointInput} required />
