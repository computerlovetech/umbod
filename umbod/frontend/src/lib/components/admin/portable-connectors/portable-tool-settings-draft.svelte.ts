import type { InvocationPolicyConflict, InvocationPolicyMode } from '#lib/admin/invocation-policy.js';
import { policyOperations, type Capabilities, type CapabilityPatch } from '#lib/admin/capability-contract.js';
import type { PortableConnectorRuntime } from '#lib/admin/portable-connectors/domain/schemas.js';
import { InvocationPolicyDraftState } from '#lib/components/admin/tools/invocation-policy-draft-state.svelte.js';

type RuntimeTool = PortableConnectorRuntime['tools'][number];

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

  get request(): CapabilityPatch {
    const operations: CapabilityPatch['operations'] = [];
    for (const [capability_key, enabled] of this.#activation) {
      operations.push({
        operation: 'set_capability_activation', capability_kind: 'tool', capability_key, activation_status: enabled ? 'enabled' : 'disabled'
      });
    }
    operations.push(...policyOperations(this.#policies.changes));
    return { operations };
  }

  activationEnabled(name: string): boolean | undefined {
    return this.#activation.get(name) ?? this.#tool(name)?.enabled;
  }

  activationChecked(name: string): boolean | undefined {
    const tool = this.#tool(name);
    if (!tool || (!tool.enabled && !tool.can_enable)) return undefined;
    return this.#activation.get(name) ?? tool.enabled;
  }

  mode(name: string): InvocationPolicyMode | undefined {
    return this.runtime()?.supported ? this.#policies.policy(name)?.mode : undefined;
  }

  hasPolicyConflict(name: string): boolean { return this.#policies.hasConflict(name); }

  toggleActivation = (name: string): void => {
    const checked = this.activationChecked(name);
    const tool = this.#tool(name);
    if (checked === undefined || !tool || this.controlsDisabled()) return;
    const enabled = !checked;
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

  accept(response: Capabilities<'tools'>): void {
    this.#activation = new Map();
    this.#policies.accept(response.tools.map((tool) => ({ tool_id: tool.name, mode: tool.invocation_mode, revision: tool.policy_revision })));
  }

  recordConflicts(conflicts: InvocationPolicyConflict[]): void {
    this.#policies.recordConflicts(conflicts.filter(({ tool_id }) => this.#policies.policy(tool_id) !== undefined));
  }

  #tool(name: string): RuntimeTool | undefined { return this.runtime()?.tools.find((tool) => tool.operation_name === name); }
}
