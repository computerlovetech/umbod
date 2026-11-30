import type { DownstreamMcpTool, DownstreamMcpToolActivationBatchRequest, DownstreamMcpToolActivationBatchResponse } from '#lib/admin/downstream-mcp-connectors.js';
import type { InvocationPolicyTool } from '#lib/admin/invocation-policy.js';
import { InvocationPolicyDraftState } from '#lib/components/admin/connectors/invocation-policy-draft-state.svelte.js';

export const downstreamMcpToolStatusFilters = ['all', 'enabled', 'disabled'] as const;
export const downstreamMcpToolPageSizes = [20, 50, 100] as const;
export type DownstreamMcpToolStatusFilter = (typeof downstreamMcpToolStatusFilters)[number];
export type DownstreamMcpToolPageSize = (typeof downstreamMcpToolPageSizes)[number];

export class DownstreamMcpToolCatalogState {
  search = $state('');
  statusFilter = $state<DownstreamMcpToolStatusFilter>('all');
  pageSize = $state<DownstreamMcpToolPageSize>(20);
  page = $state(1);
  tools: DownstreamMcpTool[];
  persistedStatuses: Record<string, DownstreamMcpTool['activation_status']>;
  pending = $state(false);
  readonly invocationPolicies: InvocationPolicyDraftState;
  submittedTools: DownstreamMcpToolActivationBatchRequest['tools'] = [];
  filteredTools = $derived.by(() => {
    const query = this.search.trim().toLowerCase();
    return this.tools.filter((tool) => {
      const matchesSearch = !query || [tool.name, tool.title, tool.description].some((value) => value.toLowerCase().includes(query));
      const matchesStatus = this.statusFilter === 'all' || tool.activation_status === this.statusFilter;
      return matchesSearch && matchesStatus;
    });
  });
  changedTools = $derived.by(() => this.tools.filter((tool) => this.persistedStatuses[tool.name] !== tool.activation_status).map((tool) => ({ tool_id: tool.name, activation_status: tool.activation_status })));
  dirty = $derived.by(() => this.changedTools.length > 0 || this.invocationPolicies.changes.length > 0);
  totalCount = $derived.by(() => this.tools.length);
  filteredCount = $derived(this.filteredTools.length);
  pageCount = $derived(Math.max(1, Math.ceil(this.filteredCount / this.pageSize)));
  paginatedTools = $derived.by(() => this.filteredTools.slice((this.page - 1) * this.pageSize, this.page * this.pageSize));
  canGoPrevious = $derived(this.page > 1);
  canGoNext = $derived(this.page < this.pageCount);

  constructor(tools: DownstreamMcpTool[], policies: InvocationPolicyTool[] = []) {
    this.tools = $state(tools);
    this.persistedStatuses = $state(Object.fromEntries(tools.map((tool) => [tool.name, tool.activation_status])));
    this.invocationPolicies = new InvocationPolicyDraftState(policies, () => !this.pending);
  }
  reconcileAuthoritativeActivations = (response: DownstreamMcpToolActivationBatchResponse): void => {
    this.persistedStatuses = Object.fromEntries(response.tools.map((tool) => [tool.tool_id, tool.activation_status]));
  };
  setSearch = (search: string): void => { this.search = search; this.page = 1; };
  setStatusFilter = (statusFilter: DownstreamMcpToolStatusFilter): void => { this.statusFilter = statusFilter; this.page = 1; };
  setPageSize = (pageSize: DownstreamMcpToolPageSize): void => { this.pageSize = pageSize; this.page = 1; };
  setToolActivation = (name: string, activationStatus: DownstreamMcpTool['activation_status']): void => {
    if (this.pending) return;
    this.tools = this.tools.map((tool) => tool.name === name ? { ...tool, activation_status: activationStatus } : tool);
  };
  beginSave = (): void => { this.submittedTools = [...this.changedTools]; this.pending = true; };
  finishSave = (response?: DownstreamMcpToolActivationBatchResponse): void => {
    if (response) {
      this.persistedStatuses = {
        ...this.persistedStatuses,
        ...Object.fromEntries(response.tools.map((tool) => [tool.tool_id, tool.activation_status]))
      };
    }
    this.submittedTools = [];
    this.pending = false;
  };
  activationRequestJson = (): string => JSON.stringify({ tools: this.changedTools });
  previousPage = (): void => { this.page = Math.max(1, this.page - 1); };
  nextPage = (): void => { this.page = Math.min(this.pageCount, this.page + 1); };
}
