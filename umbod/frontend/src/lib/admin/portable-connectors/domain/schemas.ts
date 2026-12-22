import { z } from 'zod';
import { configurationFor, configurationInputSchema } from '../../configuration-contract';
import { httpTargetChangesSchema, httpTargetVersionsSchema, portableHttpAuthenticationSchema } from './http-authentication.js';
import { invocationPolicyModeSchema } from '../../invocation-policy.js';

export const portableConnectorSummarySchema = z.object({
  connector_id: z.uuid(),
  name: z.string(),
  description: z.string(),
  status: z.literal('inactive'),
  configured: z.boolean()
});

export const portableConnectorFieldSchema = z.object({
  name: z.string(),
  label: z.string(),
  required: z.boolean(),
  min_length: z.int().nonnegative(),
  max_length: z.int().nonnegative(),
  choices: z.array(z.string())
});

const draftSchema = configurationInputSchema.required().partial({ configuration: true }).extend({
  expected_active_revision_id: z.uuidv4(),
  http_targets: httpTargetChangesSchema,
  expected_http_versions: httpTargetVersionsSchema.optional()
}).refine(({ http_targets, expected_http_versions: versions = {} }) =>
  Object.keys(versions).every((id) => Object.hasOwn(http_targets, id)) &&
  Object.entries(http_targets).every(([id, change]) => change !== null || Object.hasOwn(versions, id))
);

export type PortableConfigurationChanges = z.infer<typeof draftSchema>;

export const portableConfigurationChangesSchema = draftSchema.refine(({ http_targets }) => !Object.values(http_targets).includes(null));
export const bindingBatchChangesSchema = draftSchema.refine(({ http_targets }) => Object.values(http_targets).includes(null));

export function emptyTargetChanges(revision: string): Omit<PortableConfigurationChanges, 'configuration' | 'expected_revision'> {
  return { expected_active_revision_id: revision, http_targets: {} };
}

const portableForm = z.object({
  http_authentication: portableHttpAuthenticationSchema,
  connector: portableConnectorSummarySchema,
  fields: z.array(portableConnectorFieldSchema.extend({ writeOnly: z.literal(false).optional() })),
  configuration: z.record(z.string(), z.string()).nullable(),
  revision: z.string()
});

export function portableConfigurationFor(id: string, saved: boolean): z.ZodType<PortableConnectorConfiguration> {
  return configurationFor('portable', id, saved).safeExtend({
    http_authentication: portableHttpAuthenticationSchema
  }).transform((form): unknown => ({
    http_authentication: form.http_authentication,
    connector: {
      connector_id: form.resource.id, name: form.display_name, description: form.description,
      status: 'inactive', configured: form.configured
    },
    fields: Object.entries(form.schema.properties).map(([name, field]) => ({
      name, label: field.title, writeOnly: field.writeOnly, required: form.schema.required.includes(name),
      min_length: field.minLength, max_length: field.maxLength, choices: field.enum ?? []
    })),
    configuration: form.configured ? form.values : null,
    revision: form.revision
  })).pipe(portableForm);
}

const portableRuntimeDiagnosticSchema = z.enum([
  'ready', 'not_configured', 'missing_http_authentication', 'unchecked', 'rejected', 'unsupported_deployment', 'unsupported_inventory',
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

export type PortableRuntimeDiagnostic = z.infer<typeof portableRuntimeDiagnosticSchema>;
export type PortableConnectorRuntime = z.infer<typeof portableConnectorRuntimeSchema>;
export type PortableConnectorSummary = z.infer<typeof portableConnectorSummarySchema>;
export type PortableConnectorField = z.infer<typeof portableConnectorFieldSchema>;
export type PortableConnectorConfiguration = z.infer<typeof portableForm>;
export type PortableConfigurationInput = z.infer<typeof configurationInputSchema>;
