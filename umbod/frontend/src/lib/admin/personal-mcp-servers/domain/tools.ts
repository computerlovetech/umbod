import { z } from 'zod';
import { nullishOptional } from '../../infrastructure/schema';

const metadata = z.record(z.string(), z.json());
const contract = z.object({
  identity: z.strictObject({ connector_id: z.string().min(1), downstream_name: z.string().min(1) }),
  title: z.string(),
  description: z.string(),
  input_schema: metadata,
  annotations: metadata,
  execution: metadata
});
const discoveredTool = z.discriminatedUnion('output_schema_status', [
  contract.extend({ output_schema_status: z.literal('present'), output_schema: metadata }),
  contract.extend({ output_schema_status: z.literal('absent') })
]);
const fingerprint = z.string().regex(/^[0-9a-f]{64}$/);
const activation = z.enum(['enabled', 'disabled']);
const candidate = z.strictObject({
  fingerprint,
  contract: discoveredTool,
  available: z.boolean(),
  activation_status: activation
});

export const personalToolPolicySchema = z.strictObject({
  connector_id: z.string().min(1),
  revision: z.string().min(1),
  approved_at: nullishOptional(z.string()),
  tools: z.array(discoveredTool),
  candidates: z.array(candidate)
}).refine(({ connector_id, tools, candidates }) => {
  const active = candidates.filter((item) => item.activation_status === 'enabled');
  return tools.every((tool) => tool.identity.connector_id === connector_id)
    && candidates.every((item) => item.contract.identity.connector_id === connector_id)
    && new Set(candidates.map((item) => item.fingerprint)).size === candidates.length
    && new Set(active.map((item) => item.contract.identity.downstream_name)).size === active.length;
});

export const personalToolChangeLimit = 256;

export const personalToolChangesSchema = z.strictObject({
  expected_revision: z.string().min(1).max(128),
  operations: z.array(z.strictObject({
    capability_key: z.string().min(1).max(128),
    fingerprint,
    activation_status: activation
  })).min(1).max(personalToolChangeLimit).refine((items) => new Set(items.map((item) => item.capability_key)).size === items.length)
});

export type PersonalToolPolicy = z.infer<typeof personalToolPolicySchema>;
export type PersonalToolChanges = z.infer<typeof personalToolChangesSchema>;
export type PersonalToolCandidate = z.infer<typeof candidate>;
