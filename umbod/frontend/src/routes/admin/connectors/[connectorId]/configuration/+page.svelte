<script lang="ts">
  import { resolve } from '$app/paths';
  import { page } from '$app/state';
  import { operationState } from '#lib/admin/operations/operation-state.svelte.js';
  import ConnectorConfigurationForm from '#lib/components/admin/connectors/ConnectorConfigurationForm.svelte';
  import type { ConnectorConfigurationPageData } from '#lib/admin/connectors.js';

  type ActionData = {
    status?: string;
    connectorId?: string;
    errorMessage?: string;
    successMessage?: string;
    values?: Record<string, string>;
  } | null;

  let { data }: { data: ConnectorConfigurationPageData } = $props();
  const backHref = resolve('/admin/(connector-workspace)/connectors');
  const form = $derived(operationState.forOwner({ route: page.url.pathname, connectorId: page.params.connectorId }) as ActionData);
</script>

<svelte:head>
  <title>Connector configuration</title>
</svelte:head>

<div class="admin-page">
  <a class="admin-back-link" href={backHref}>← Connectors</a>

  {#if data.status === 'ready'}
    <h1 class="admin-title">{data.connector.name}</h1>
    <ConnectorConfigurationForm connector={data.connector} fields={data.fields} {form} operation="saveConfigurationAndReturn" />
  {:else}
    <div class="admin-message admin-message-error failure-state">
      <p>{data.message}</p>
      <a class="admin-back-link" href={backHref}>Back to connectors</a>
    </div>
  {/if}
</div>

<style>
  .failure-state p {
    margin: 0 0 12px;
  }

  .failure-state .admin-back-link {
    margin-bottom: 0;
  }
</style>
