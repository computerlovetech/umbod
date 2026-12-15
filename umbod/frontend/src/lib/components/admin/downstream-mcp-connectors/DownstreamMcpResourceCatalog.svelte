<script lang="ts">
  import { browserSubmit } from '#lib/admin/operations/browser-submit.js';
  import { untrack } from 'svelte';
  import { CapabilitySnapshot } from '#lib/admin/capability-views.js';
  import type { ResourceCatalog as ResourceCatalogData } from '#lib/admin/capability-catalogs.js';
  import ResourceCatalog from '#lib/components/admin/capability-catalogs/ResourceCatalog.svelte';
  import AdminSaveAction from '#lib/components/admin/shared/AdminSaveAction.svelte';
  import { useToast } from '#lib/components/feedback/index.js';
  import { DownstreamMcpResourceCatalogState } from './downstream-mcp-resource-catalog-state.svelte';

  let {
    connectorId,
    catalog: initialCatalog,
    onsaved = () => {}
  }: {
    connectorId: string;
    catalog: ResourceCatalogData;
    onsaved?: (connectorId: string, catalog: ResourceCatalogData) => void;
  } = $props();

  const state = new DownstreamMcpResourceCatalogState(untrack(() => initialCatalog));
  const toast = useToast();
</script>

<ResourceCatalog
  embedded
  heading="Resource catalog"
  emptyMessage="No resources are available"
  catalog={state.catalog}
  activationEnabled={state.activationEnabled}
  onActivationChange={state.setResourceActivation}
  dirty={state.dirty}
  pending={state.pending}
>
  <form
    method="POST"
    data-operation="saveResourceActivations"
    class="save-form"
    use:browserSubmit={({ onComplete }) => {
      const submittedConnectorId = connectorId;
      onComplete(() => state.finishSave());
      state.beginSave();
      return async ({ update, result }) => {
        await update({ invalidateAll: false, reset: false });
        if (result.type === 'failure') {
          const snapshot = CapabilitySnapshot.read(result.data.snapshot, submittedConnectorId, 'resources');
          if (snapshot) state.reconcileAuthoritative(snapshot.activations);
          state.finishSave();
          toast.error('Could not save resource changes');
          return;
        }
        if (result.type !== 'success') return;
        const snapshot = CapabilitySnapshot.read(result.data.snapshot, submittedConnectorId, 'resources');
        if (!snapshot) throw new Error('Invalid resource save result');
        state.finishSave(snapshot.activations);
        onsaved(submittedConnectorId, state.catalog);
        toast.success('Resource changes saved');
      };
    }}
  >
    <input type="hidden" name="connectorId" value={connectorId} />
    <input type="hidden" name="resourceActivations" value={state.activationRequestJson()} />
    <AdminSaveAction
      label="Save resources"
      loadingLabel="Saving resources..."
      loading={state.pending}
      disabled={!state.dirty || state.pending}
      message={state.pending ? 'Saving resource changes' : state.dirty ? 'Resource changes are not saved' : 'Resource changes saved'}
      tone={state.pending ? 'saving' : state.dirty ? 'warning' : 'success'}
      icon={state.dirty ? '!' : '✓'}
    />
  </form>
</ResourceCatalog>

<style>
  .save-form { align-items: center; display: flex; justify-content: flex-end; margin: 0; }
</style>
