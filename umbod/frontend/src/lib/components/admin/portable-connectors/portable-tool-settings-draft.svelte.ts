import type { InvocationPolicyConflict, InvocationPolicyMode } from '#lib/admin/invocation-policy.js';
import type { PortableConnectorRuntime, PortableToolActivationBatchRequest, PortableToolActivationBatchResponse } from '#lib/admin/portable-connectors/domain/schemas.js';
import { InvocationPolicyDraftState } from '../connectors/invocation-policy-draft-state.svelte.js';

type RuntimeTool = PortableConnectorRuntime['tools'][number];
type ToolChange = PortableToolActivationBatchRequest['tools'][number];

export class PortableToolSettingsDraft {
  #activation = $state.raw(new Map<string, boolean>());
  #policies = new InvocationPolicyDraftState();

  constructor(
    private readonly runtime: () => PortableConnectorRuntime | undefined,
    private readonly controlsDisabled: () => boolean
  ) {}

  get dirty(): boolean { return this.#activation.size > 0 || this.#policies.changes.length > 0; }

  get canEdit(): boolean {
    const runtime = this.runtime();
    return runtime?.tools.some((tool) => runtime.supported || tool.enabled || tool.can_enable) ?? false;
  }

  get canSave(): boolean { return this.canEdit && this.dirty && !this.controlsDisabled(); }

  get request(): PortableToolActivationBatchRequest {
    const tools = new Map<string, ToolChange>();
    for (const [tool_id, enabled] of this.#activation) {
      tools.set(tool_id, { tool_id, activation_status: enabled ? 'enabled' : 'disabled' });
    }
    for (const { tool_id, mode, expected_revision } of this.#policies.changes) {
      tools.set(tool_id, { ...tools.get(tool_id), tool_id, invocation_mode: mode, expected_policy_revision: expected_revision });
    }
    return { tools: [...tools.values()] };
  }

  activationAction(name: string): 'Enable' | 'Disable' | undefined {
    const tool = this.#tool(name);
    if (!tool) return undefined;
    return (this.#activation.get(name) ?? tool.enabled) ? 'Disable' : tool.enabled || tool.can_enable ? 'Enable' : undefined;
  }

  hasActivationChange(name: string): boolean { return this.#activation.has(name); }

  mode(name: string): InvocationPolicyMode | undefined {
    return this.runtime()?.supported ? this.#policies.policy(name)?.mode : undefined;
  }

  hasPolicyConflict(name: string): boolean { return this.#policies.hasConflict(name); }

  toggleActivation = (name: string): void => {
    const action = this.activationAction(name);
    const tool = this.#tool(name);
    if (!action || !tool || this.controlsDisabled()) return;
    const enabled = action === 'Enable';
    const drafts = new Map(this.#activation);
    if (enabled === tool.enabled) drafts.delete(name);
    else drafts.set(name, enabled);
    this.#activation = drafts;
  };

  setMode = (name: string, mode: InvocationPolicyMode): void => {
    if (this.mode(name) && !this.controlsDisabled()) this.#policies.setMode(name, mode);
  };

  rebase(runtime: PortableConnectorRuntime): void {
    this.#activation = new Map(runtime.tools.flatMap((tool): [string, boolean][] => {
      const enabled = this.#activation.get(tool.operation_name);
      if (enabled === undefined || enabled === tool.enabled || (enabled && !tool.can_enable)) return [];
      return [[tool.operation_name, enabled]];
    }));
    this.#policies.rebase(runtime.supported ? runtime.tools.map((tool) => ({ tool_id: tool.operation_name, mode: tool.invocation_mode, revision: tool.policy_revision })) : []);
  }

  accept(response: PortableToolActivationBatchResponse): void {
    this.#activation = new Map();
    this.#policies.accept(response.tools.map((tool) => ({ tool_id: tool.tool_id, mode: tool.invocation_mode, revision: tool.policy_revision })));
  }

  recordConflicts(conflicts: InvocationPolicyConflict[]): void {
    this.#policies.recordConflicts(conflicts.filter(({ tool_id }) => this.#policies.policy(tool_id) !== undefined));
  }

  #tool(name: string): RuntimeTool | undefined { return this.runtime()?.tools.find((tool) => tool.operation_name === name); }
}
