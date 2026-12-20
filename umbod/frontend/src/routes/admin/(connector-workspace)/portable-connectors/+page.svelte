<script lang="ts">
  import { goto } from '$app/navigation';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import { getAddConnector } from '#lib/components/admin/connectors/add-connector-state.svelte.js';
  import PortableConnectorWorkspace from '#lib/components/admin/portable-connectors/PortableConnectorWorkspace.svelte';
  import { PortableConnectorConfigurationSelection } from '#lib/components/admin/portable-connectors/portable-connector-workspace-state.svelte.js';
  import type { PageData } from './$types';

  let { data }: { data: PageData } = $props();
  const api = adminApi().portableConnectors;
  const addConnector = getAddConnector();
  const configurationSelection = new PortableConnectorConfigurationSelection();
</script>

{#if data.invalidReview}
  <p role="alert">This revision link is invalid or unavailable. Inspect the current revision again.</p>
{:else}
  {#key data}
    <PortableConnectorWorkspace {data} {api} {addConnector} {configurationSelection} navigate={(href, options) => goto(href, { reset: false, ...options })} />
  {/key}
{/if}
