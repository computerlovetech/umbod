<script lang="ts">
  import { operationState } from '#lib/admin/operations/operation-state.svelte.js';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import { loadConnectorConfiguration } from '#lib/admin/connectors-api.js';
  import { beforeNavigate } from '$app/navigation';
  import { page } from '$app/state';
  import { onMount } from 'svelte';
  import ConnectorCatalogModal from '#lib/components/admin/connectors/ConnectorCatalogModal.svelte';
  import { getAddConnector } from '#lib/components/admin/connectors/add-connector-state.svelte.js';
  import ConnectorList from '#lib/components/admin/connectors/ConnectorList.svelte';
  import { ConnectorCatalogState } from '#lib/components/admin/connectors/connector-catalog-state.svelte.js';
  import { emptyPromptCatalog, emptyResourceCatalog } from '#lib/admin/capability-catalogs.js';
  import type { PageData } from './$types';

  type ConfigurationFeedback = {
    status?: string;
    successMessage?: string;
    errorMessage?: string;
  };

  let { data }: { data: PageData } = $props();
  const native = adminApi().configuration.native;
  const catalogState = new ConnectorCatalogState({
    loadConfiguration: (id, signal) => loadConnectorConfiguration(native, id, signal),
    clearFeedback: () => operationState.replace(null)
  });
  const form = $derived(operationState.forOwner({ route: page.url.pathname, connectorId: catalogState.selectedConnectorId }) as ConfigurationFeedback);
  beforeNavigate(({ to }) => catalogState.navigating(
    to?.url.pathname === page.url.pathname ? to.url.searchParams.get('connector') : null
  ));
  const addConnector = getAddConnector();

  onMount(() => addConnector.registerSetup({
    kind: 'native',
    nativeAvailable: () => data.nativeAvailable,
    nativeUnavailable: () => data.unavailableKinds.includes('native'),
    disabled: () => false,
    create: catalogState.show
  }));
</script>

{#key data}
    <ConnectorList
      unifiedRows={data.unifiedRows}
      unavailableKinds={data.unavailableKinds}
      connectors={data.connectors.filter((connector) => connector.isConfigured)}
      selectedConnectorId={data.selectedConnectorId}
      initialDetail={data.selectedDetail && data.selectedConnectorId ? { detail: data.selectedDetail, promptCatalog: data.selectedPromptCatalog ?? emptyPromptCatalog(), resourceCatalog: data.selectedResourceCatalog ?? emptyResourceCatalog(), invocationPolicies: data.invocationPolicies ?? [] } : undefined}
      initialDetailFailed={data.selectedDetailFailed}
      onconfigure={catalogState.showConfigure}
    />
{/key}
{#if data.status !== 'failed'}
  <ConnectorCatalogModal
    state={catalogState}
    connectors={data.connectors}
    {form}
    onbacktotype={() => addConnector.reopen('native')}
  />
{/if}
