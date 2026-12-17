import { z } from 'zod';
import { exposureSchema, setToolExposureSchema } from './tool-exposure';
import { capabilityDescriptionResponseSchema, capabilityDescriptionSchema, connectorKindSchema, type ConnectorKind } from './capability-descriptions';
import { promptSchema, resourceWireSchema } from './capability-catalogs';
import { invocationPolicyModeSchema, type InvocationPolicyChanges } from './invocation-policy';

const revision = z.int().nonnegative();
const key = z.string().min(1);
const activation = z.enum(['enabled', 'disabled']);
const defaults = ['tools', 'prompts', 'resources', 'description'] as const;
const section = z.enum([...defaults, 'exposure']);
export const capabilitySelectionSchema = z.strictObject({
  kind: connectorKindSchema,
  id: key.refine((value) => value === value.trim() && value !== '.' && value !== '..'),
  include: z.array(section).refine((value) => new Set(value).size === value.length)
}).refine(({ kind, id, include }) => kind !== 'portable' || (
  z.uuid().safeParse(id).success && id === id.toLowerCase() && include.every((field) => field === 'tools' || field === 'description' || field === 'exposure')
));

export const capabilityPatchSchema = z.strictObject({
  operations: z.array(z.discriminatedUnion('operation', [
    setToolExposureSchema,
    z.strictObject({
      operation: z.literal('set_capability_activation'),
      capability_kind: z.enum(['tool', 'prompt', 'resource', 'resource_template']),
      capability_key: key,
      activation_status: activation
    }),
    z.strictObject({
      operation: z.literal('set_capability_invocation_policy'),
      capability_kind: z.literal('tool'),
      capability_key: key,
      mode: invocationPolicyModeSchema,
      expected_revision: revision
    }),
    z.strictObject({
      operation: z.literal('set_capability_description'),
      description: capabilityDescriptionSchema,
      expected_revision: revision
    }),
    z.strictObject({ operation: z.literal('use_system_capability_description'), expected_revision: revision })
  ])).min(1).refine((operations) => {
    const targets = operations.map((op) => 'capability_key' in op
      ? [op.operation, op.capability_kind, op.capability_key].join(':')
      : op.operation === 'set_tool_exposure' ? 'exposure' : 'description');
    return new Set(targets).size === targets.length;
  })
});

const jsonObject = z.record(z.string(), z.json());
const tool = z.strictObject({
  name: key, title: z.string(), description: z.string(), input_schema: jsonObject, output_schema: jsonObject.nullable(),
  activation_status: activation, invocation_mode: invocationPolicyModeSchema, policy_revision: revision
});
const identity = z.strictObject({ connector_kind: connectorKindSchema, connector_id: key });
const fields = z.strictObject({
  tools: z.array(tool).refine((tools) => new Set(tools.map((item) => item.name)).size === tools.length),
  tools_status: z.enum(['available', 'unavailable']),
  discovered_at: z.string().nullable(),
  prompts: z.array(promptSchema),
  resources: z.array(resourceWireSchema),
  exposure: exposureSchema,
  description: capabilityDescriptionResponseSchema
});

export type CapabilityPatch = z.infer<typeof capabilityPatchSchema>;
export function policyOperations(changes: InvocationPolicyChanges): CapabilityPatch['operations'] {
  return changes.map(({ tool_id, mode, expected_revision }) => ({
    operation: 'set_capability_invocation_policy', capability_kind: 'tool', capability_key: tool_id, mode, expected_revision
  }));
}

export type CapabilitySection = z.infer<typeof section>;
type Fields = z.infer<typeof fields>;
export type Capabilities<S extends CapabilitySection = never> = z.infer<typeof identity> & Partial<Fields> &
  Pick<Fields, S | ('tools' extends S ? 'tools_status' | 'discovered_at' : never)>;

export function capabilitiesSchema(kind: ConnectorKind, id: string, include: readonly CapabilitySection[]): z.ZodType<Capabilities> {
  const selected = new Set<string>(include.length ? include : kind === 'portable' ? ['tools', 'description'] : defaults);
  if (selected.has('tools')) {
    selected.add('tools_status');
    selected.add('discovered_at');
  }
  return identity.extend(fields.partial().shape).refine((value) =>
    value.connector_kind === kind && value.connector_id === id &&
    Object.keys(fields.shape).every((field) => selected.has(field) === Object.hasOwn(value, field)) &&
    (!value.description || (value.description.connector_kind === kind && value.description.connector_id === id))
  );
}

export interface ConnectorCapabilities {
  get<const S extends readonly CapabilitySection[] = []>(kind: ConnectorKind, id: string, include?: S, signal?: AbortSignal): Promise<Capabilities<number extends S['length'] ? never : S[number]>>;
  patch<const S extends readonly CapabilitySection[] = []>(kind: ConnectorKind, id: string, body: CapabilityPatch, include?: S, signal?: AbortSignal): Promise<Capabilities<number extends S['length'] ? never : S[number]>>;
}
