<script lang="ts">
  import { browserSubmit } from '#lib/admin/operations/browser-submit.js';
  import { untrack } from 'svelte';
  import { CapabilitySnapshot } from '#lib/admin/capability-views.js';
  import type { DownstreamMcpTool } from '#lib/admin/downstream-mcp-connectors.js';
  import ToolCatalog from '#lib/components/admin/tools/ToolCatalog.svelte';
  import ToolSaveBar from '#lib/components/patterns/catalogues/ToolSaveBar.svelte';
  import AdminSaveAction from '#lib/components/admin/shared/AdminSaveAction.svelte';
  import { useToast } from '#lib/components/feedback/index.js';
  import DownstreamMcpToolActivationToggle from './DownstreamMcpToolActivationToggle.svelte';
  import InvocationPolicyControl from '#lib/components/admin/tools/InvocationPolicyControl.svelte';
  import { invocationPolicyConflictSchema, type InvocationPolicyTool } from '#lib/admin/invocation-policy.js';
  import { DownstreamMcpToolCatalogState } from './downstream-mcp-tool-catalog-state.svelte';

  let { connectorId, tools, policies = [], onsaved = () => {}, onpoliciessaved = () => {} }: {
    connectorId: string;
    tools: DownstreamMcpTool[];
    policies?: InvocationPolicyTool[];
    onsaved?: (connectorId: string, tools: DownstreamMcpTool[]) => void;
    onpoliciessaved?: (connectorId: string, policies: InvocationPolicyTool[]) => void;
  } = $props();
  const catalog = new DownstreamMcpToolCatalogState(untrack(() => tools), untrack(() => policies));
  const toast = useToast();
</script>

<div class="catalog">
  <ToolSaveBar message={catalog.pending ? 'Saving tool changes' : catalog.dirty ? 'Unsaved tool changes' : 'All tool changes saved'} dirty={catalog.dirty} pending={catalog.pending}>
    <form method="POST" data-operation="saveToolActivations" class="save-tools" use:browserSubmit={({ onComplete }) => {
      const submittedConnectorId = connectorId;
      onComplete(() => catalog.finishSave());
      catalog.beginSave();
      return async ({ update, result }) => {
        await update({ invalidateAll: false, reset: false });
        if (result.type === 'failure') {
          const resultData = result.data && typeof result.data === 'object' ? result.data : undefined;
          const conflicts = resultData && 'policyConflicts' in resultData ? invocationPolicyConflictSchema.array().safeParse(resultData.policyConflicts) : undefined;
          const snapshot = CapabilitySnapshot.read(resultData?.snapshot, submittedConnectorId, 'tools');
          if (snapshot) {
            catalog.invocationPolicies.rebase(snapshot.policies);
            catalog.reconcileAuthoritativeActivations(snapshot.activations);
          }
          if (conflicts?.success) catalog.invocationPolicies.recordConflicts(conflicts.data);
          catalog.finishSave();
          toast.error(conflicts?.success ? 'Policies changed by another administrator. Review and save again.' : 'Could not save tool changes');
          return;
        }
        if (result.type !== 'success') return;
        const snapshot = CapabilitySnapshot.read(result.data.snapshot, submittedConnectorId, 'tools');
        if (!snapshot) throw new Error('Invalid tool save result');
        catalog.finishSave(snapshot.activations);
        catalog.invocationPolicies.accept(snapshot.policies);
        onpoliciessaved(submittedConnectorId, snapshot.policies);
        onsaved(submittedConnectorId, catalog.tools);
        toast.success('Tool changes saved');
      };
    }}>
      <input type="hidden" name="connectorId" value={connectorId} />
      <input type="hidden" name="toolActivations" value={catalog.activationRequestJson()} />
      <input type="hidden" name="invocationPolicies" value={catalog.invocationPolicies.requestJson} />
      <AdminSaveAction label="Save tools" loadingLabel="Saving tools..." loading={catalog.pending} disabled={!catalog.dirty || catalog.pending} message={catalog.pending ? 'Saving tool changes' : catalog.dirty ? 'Tool changes are not saved' : 'Tool changes saved'} tone={catalog.pending ? 'saving' : catalog.dirty ? 'warning' : 'success'} icon={catalog.dirty ? '!' : '✓'} />
    </form>
  </ToolSaveBar>
  <ToolCatalog listing={catalog.listing} emptyMessage="No tools have been discovered. Run discovery to inspect downstream tools.">
    {#snippet controls(tool: DownstreamMcpTool)}
      <DownstreamMcpToolActivationToggle {tool} disabled={catalog.pending} onActivationChange={catalog.setToolActivation} />
      <InvocationPolicyControl toolId={tool.name} mode={catalog.invocationPolicies.mode(tool.name)} disabled={catalog.pending || !catalog.invocationPolicies.policy(tool.name)} conflict={catalog.invocationPolicies.hasConflict(tool.name)} onchange={catalog.invocationPolicies.setMode} />
    {/snippet}
  </ToolCatalog>
</div>

<style>
  .catalog { color: var(--admin-ink); }
  .save-tools { align-items: center; display: flex; justify-content: flex-end; margin: 0; }
</style>
