import type { InvocationPolicyBatchUpdateRequest, InvocationPolicyConflict, InvocationPolicyMode, InvocationPolicyTool } from '#lib/admin/invocation-policy.js';

type PoliciesByTool = Record<string, InvocationPolicyTool>;

function indexPolicies(policies: InvocationPolicyTool[]): PoliciesByTool {
  return Object.fromEntries(policies.map((policy) => [policy.tool_id, policy]));
}

export class InvocationPolicyDraftState {
  #persisted = $state.raw<PoliciesByTool>({});
  #drafts = $state.raw<PoliciesByTool>({});
  #conflicts = $state.raw<string[]>([]);

  changes: InvocationPolicyBatchUpdateRequest['tools'] = $derived.by(() =>
    Object.values(this.#drafts).flatMap((draft) => {
      const persisted = this.#persisted[draft.tool_id];
      return persisted && persisted.mode !== draft.mode
        ? [{ tool_id: draft.tool_id, mode: draft.mode, expected_revision: persisted.revision }]
        : [];
    })
  );
  requestJson = $derived(JSON.stringify({ tools: this.changes }));

  constructor(policies: InvocationPolicyTool[] = [], private readonly canEdit: () => boolean = () => true) {
    this.replace(policies);
  }

  get savedPolicies(): InvocationPolicyTool[] { return Object.values(this.#persisted); }

  policy = (toolId: string): InvocationPolicyTool | undefined => Object.hasOwn(this.#drafts, toolId) ? this.#drafts[toolId] : undefined;
  mode = (toolId: string): InvocationPolicyMode => this.policy(toolId)?.mode ?? 'direct';
  hasConflict = (toolId: string): boolean => this.#conflicts.includes(toolId);

  setMode = (toolId: string, mode: InvocationPolicyMode): void => {
    const policy = this.policy(toolId);
    if (!this.canEdit() || !policy) return;
    this.#drafts = { ...this.#drafts, [toolId]: { ...policy, mode } };
    this.#pruneConflicts();
  };

  replace = (policies: InvocationPolicyTool[]): void => {
    this.#persisted = indexPolicies(policies);
    this.#drafts = this.#persisted;
    this.#conflicts = [];
  };

  accept = (policies: InvocationPolicyTool[]): void => {
    const incoming = indexPolicies(policies);
    this.#persisted = { ...this.#persisted, ...incoming };
    this.#drafts = { ...this.#drafts, ...incoming };
    this.#pruneConflicts();
  };

  rebase = (policies: InvocationPolicyTool[]): void => {
    const editedModes = new Map(this.changes.map(({ tool_id, mode }) => [tool_id, mode]));
    this.#persisted = indexPolicies(policies);
    this.#drafts = indexPolicies(policies.map((policy) => ({ ...policy, mode: editedModes.get(policy.tool_id) ?? policy.mode })));
    this.#pruneConflicts();
  };

  recordConflicts = (conflicts: InvocationPolicyConflict[]): void => {
    const incoming = conflicts
      .filter(({ tool_id, current_revision }) => (this.#persisted[tool_id]?.revision ?? -1) <= current_revision)
      .map(({ tool_id, current_mode, current_revision }) => ({ tool_id, mode: current_mode, revision: current_revision }));
    this.#persisted = { ...this.#persisted, ...indexPolicies(incoming) };
    this.#conflicts = [...new Set([...this.#conflicts, ...conflicts.map(({ tool_id }) => tool_id)])];
    this.#pruneConflicts();
  };

  #pruneConflicts(): void {
    if (this.#conflicts.length === 0) return;
    const dirty = new Set(this.changes.map(({ tool_id }) => tool_id));
    this.#conflicts = this.#conflicts.filter((id) => dirty.has(id));
  }
}
