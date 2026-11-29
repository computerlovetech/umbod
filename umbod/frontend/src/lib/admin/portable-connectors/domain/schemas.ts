import { z } from 'zod';
import { connectorToolActivationBatchResponseSchema } from '../../connectors.js';
import { invocationPolicyModeSchema } from '../../invocation-policy.js';

export const portableConnectorSummarySchema = z.object({
  connector_id: z.uuid(),
  name: z.string(),
  description: z.string(),
  status: z.literal('inactive'),
  configured: z.boolean()
});

export const portableConnectorListSchema = z.object({
  connectors: z.array(portableConnectorSummarySchema)
});

const portableConnectorFieldSchema = z.object({
  name: z.string(),
  label: z.string(),
  required: z.boolean(),
  min_length: z.int().nonnegative(),
  max_length: z.int().nonnegative(),
  choices: z.array(z.string())
});

export const portableConnectorConfigurationSchema = z.object({
  connector: portableConnectorSummarySchema,
  fields: z.array(portableConnectorFieldSchema),
  configuration: z.record(z.string(), z.string()).nullable()
});

export const portableConfigurationInputSchema = z.strictObject({
  configuration: z.record(z.string(), z.string())
});

export const portableConnectorToolsSchema = z.discriminatedUnion('status', [
  z.object({
    status: z.literal('available'),
    tools: z.array(z.object({
      operation_name: z.string(),
      description: z.string(),
      input_schema: z.record(z.string(), z.json())
    }))
  }),
  z.object({ status: z.literal('keys_only'), tool_keys: z.array(z.string()) }),
  z.object({ status: z.literal('unavailable') })
]);

const portableRuntimeDiagnosticSchema = z.enum([
  'ready', 'not_configured', 'unchecked', 'rejected', 'unsupported_deployment', 'unsupported_inventory',
  'pinned_source_unavailable', 'temporarily_unavailable', 'preparation_failed'
]);

export const portableRuntimeEligibilityErrorSchema = z.object({
  detail: z.object({ code: z.literal('portable_runtime_not_eligible'), reason: portableRuntimeDiagnosticSchema })
});

export const portableConnectorRuntimeSchema = z.object({
  supported: z.boolean(),
  published: z.boolean(),
  ready: z.boolean(),
  diagnostic: portableRuntimeDiagnosticSchema,
  can_publish: z.boolean(),
  tools: z.array(z.object({
    operation_name: z.string(),
    enabled: z.boolean(),
    can_enable: z.boolean(),
    invocation_mode: invocationPolicyModeSchema,
    policy_revision: z.int().nonnegative()
  }))
});

const portableToolActivationItemSchema = z.union([
  z.strictObject({ tool_id: z.string().min(1), activation_status: z.enum(['enabled', 'disabled']) }),
  z.strictObject({ tool_id: z.string().min(1), invocation_mode: invocationPolicyModeSchema, expected_policy_revision: z.int().nonnegative() })
]);
export const portableToolActivationBatchRequestSchema = z.strictObject({
  tools: z.array(portableToolActivationItemSchema).min(1)
}).refine(({ tools }) => new Set(tools.map(({ tool_id }) => tool_id)).size === tools.length, 'Tool IDs must be unique');
export const portableToolActivationBatchResponseSchema = connectorToolActivationBatchResponseSchema.extend({ connector_id: z.uuid() });

export type PortableRuntimeDiagnostic = z.infer<typeof portableRuntimeDiagnosticSchema>;
export type PortableToolActivationBatchRequest = z.infer<typeof portableToolActivationBatchRequestSchema>;
export type PortableConnectorRuntime = z.infer<typeof portableConnectorRuntimeSchema>;
export type PortableConnectorTools = z.infer<typeof portableConnectorToolsSchema>;
export type PortableConnectorSummary = z.infer<typeof portableConnectorSummarySchema>;
export type PortableConnectorList = z.infer<typeof portableConnectorListSchema>;
export type PortableConnectorField = z.infer<typeof portableConnectorFieldSchema>;
export type PortableConnectorConfiguration = z.infer<typeof portableConnectorConfigurationSchema>;
export type PortableConfigurationInput = z.infer<typeof portableConfigurationInputSchema>;
