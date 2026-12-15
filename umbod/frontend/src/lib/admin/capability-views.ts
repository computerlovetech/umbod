import type { Capabilities, ConnectorCapabilities } from './capability-contract';
import { connectorCapabilities, type ConnectorCapability } from './connector-capabilities';
import { mapResourceCatalog, resourceActivationKey, type CapabilityActivationStatus, type PromptCatalog, type ResourceCatalog } from './capability-catalogs';
import type { InvocationPolicyTool } from './invocation-policy';

type Catalogs = {
  catalog: Pick<Capabilities<'tools'>, 'tools' | 'discovered_at'>;
  promptCatalog: PromptCatalog;
  resourceCatalog: ResourceCatalog;
  invocationPolicies: InvocationPolicyTool[];
};

export async function loadCatalogs(api: ConnectorCapabilities, kind: 'native' | 'downstream_mcp', id: string): Promise<Catalogs> {
  const { tools, discovered_at, prompts, resources } = await api.get(kind, id, connectorCapabilities);
  return {
    catalog: { tools, discovered_at },
    promptCatalog: { prompts },
    resourceCatalog: mapResourceCatalog(resources),
    invocationPolicies: policiesFor(tools)
  };
}

function policiesFor(tools: Capabilities<'tools'>['tools']): InvocationPolicyTool[] {
  return tools.map(({ name, invocation_mode, policy_revision }) => ({
    tool_id: name, mode: invocation_mode, revision: policy_revision
  }));
}

export type ActivationStatuses = Record<string, CapabilityActivationStatus>;

export class CapabilitySnapshot {
  private constructor(
    readonly connectorId: string,
    readonly section: ConnectorCapability,
    readonly activations: ActivationStatuses,
    readonly policies: InvocationPolicyTool[]
  ) {}

  static from(response: Capabilities): CapabilitySnapshot {
    const { connector_id, tools, prompts, resources } = response;
    if (tools) return new CapabilitySnapshot(
      connector_id, 'tools', Object.fromEntries(tools.map((item) => [item.name, item.activation_status])), policiesFor(tools)
    );
    if (prompts) return new CapabilitySnapshot(
      connector_id, 'prompts', Object.fromEntries(prompts.map((item) => [item.name, item.activation_status])), []
    );
    if (resources) return new CapabilitySnapshot(
      connector_id, 'resources', Object.fromEntries(resources.map((item) => [resourceActivationKey(item.kind, item.uri), item.activation_status])), []
    );
    throw new Error('Expected catalogue settings');
  }

  static read(value: unknown, connectorId: string | undefined, section: ConnectorCapability): CapabilitySnapshot | undefined {
    return value instanceof CapabilitySnapshot && value.connectorId === connectorId && value.section === section ? value : undefined;
  }
}
