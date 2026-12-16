import { changedToolActivations } from '#lib/admin/connectors.js';
import type { ActivationStatuses } from '#lib/admin/capability-views.js';
import type { DownstreamMcpTool } from '#lib/admin/downstream-mcp-connectors.js';
import type { InvocationPolicyTool } from '#lib/admin/invocation-policy.js';
import { InvocationPolicyDraftState } from '#lib/components/admin/tools/invocation-policy-draft-state.svelte.js';

import { ToolCatalogState } from '#lib/components/admin/tools/tool-catalog-state.svelte.js';

export class DownstreamMcpToolCatalogState {
  readonly listing = new ToolCatalogState(() => this.tools);
  tools: DownstreamMcpTool[];
  persistedStatuses: Record<string, DownstreamMcpTool['activation_status']>;
  pending = $state(false);
  readonly invocationPolicies: InvocationPolicyDraftState;
  changedTools = $derived.by(() => changedToolActivations(this.tools, (tool) => this.persistedStatuses[tool.name]));
  dirty = $derived.by(() => this.changedTools.length > 0 || this.invocationPolicies.changes.length > 0);

  constructor(tools: DownstreamMcpTool[], policies: InvocationPolicyTool[] = []) {
    this.tools = $state(tools);
    this.persistedStatuses = $state(Object.fromEntries(tools.map((tool) => [tool.name, tool.activation_status])));
    this.invocationPolicies = new InvocationPolicyDraftState(policies, () => !this.pending);
  }
  reconcileAuthoritativeActivations = (activations: ActivationStatuses): void => {
    this.persistedStatuses = activations;
  };
  setToolActivation = (name: string, activationStatus: DownstreamMcpTool['activation_status']): void => {
    if (this.pending) return;
    this.tools = this.tools.map((tool) => tool.name === name ? { ...tool, activation_status: activationStatus } : tool);
  };
  beginSave = (): void => { this.pending = true; };
  finishSave = (activations?: ActivationStatuses): void => {
    if (activations) {
      this.persistedStatuses = activations;
      this.tools = this.tools.map((tool) => ({
        ...tool, activation_status: activations[tool.name] ?? tool.activation_status
      }));
    }
    this.pending = false;
  };
  activationRequestJson = (): string => JSON.stringify(this.changedTools);
}
