<script lang="ts">
  import { goto } from '$app/navigation';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import { getAddConnector } from '#lib/components/admin/connectors/add-connector-state.svelte.js';
  import SdkConnectorWorkspace from '#lib/components/admin/sdk-connectors/SdkConnectorWorkspace.svelte';
  import { SdkConnectorConfigurationSelection } from '#lib/components/admin/sdk-connectors/sdk-connector-workspace-state.svelte.js';
  import type { PageData } from './$types';

  let { data }: { data: PageData } = $props();
  const api = adminApi().sdkConnectors;
  const addConnector = getAddConnector();
  const configurationSelection = new SdkConnectorConfigurationSelection();
</script>

{#if data.invalidReview}
  <p role="alert">This revision link is invalid or unavailable. Inspect the current revision again.</p>
{:else}
  {#key data}
    <SdkConnectorWorkspace {data} {api} {addConnector} {configurationSelection} navigate={(href, options) => goto(href, { reset: false, ...options })} />
  {/key}
{/if}
