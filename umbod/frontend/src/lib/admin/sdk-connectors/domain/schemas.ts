import { z } from 'zod';
import { connectorAvailableActionsSchema, connectorPublicationStatusSchema, managedIconSchema } from '../../connectors.js';
import { acceptsSetting } from '#lib/components/domains/connectors/sdk/configuration-draft.js';
import { nullishOptional } from '../../infrastructure/schema.js';
import { configurationFor, configurationInputSchema, publicSettingText, settingName, settingNumber, settingScalar, settingValues } from '../../configuration-contract';
import { httpTargetChangesSchema, httpTargetVersionsSchema, sdkHttpAuthenticationSchema } from './http-authentication.js';
import { invocationPolicyModeSchema } from '../../invocation-policy.js';

export const installationSchema = nullishOptional(z.strictObject({
  distribution: z.string().regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/),
  directory: z.string().regex(/^[A-Za-z][A-Za-z0-9_]{0,63}$/),
  delivery_generation: z.number().positive().max(2 ** 63).refine(Number.isInteger),
  delivery_status: z.enum(['current', 'pending', 'failed']),
  revision_enabled: z.boolean()
}));

export const sdkConnectorSummarySchema = z.object({
  connector_id: z.uuid(),
  name: z.string(),
  description: z.string(),
  status: connectorPublicationStatusSchema,
  available_actions: connectorAvailableActionsSchema,
  icon_data_url: managedIconSchema.optional(),
  configured: z.boolean(),
  ready: z.boolean(),
  installation: installationSchema
});

export const connectionTestResult = z.strictObject({ status: z.enum(['success', 'failed']) });
export type ConnectionTestResult = z.infer<typeof connectionTestResult>;
export type SettingValue = z.infer<typeof settingScalar>;

const fieldShape = z.strictObject({
  name: settingName,
  label: z.string().refine((text) => text.trim().length > 0 && [...text].length <= 120 && publicSettingText(text)),
  required: z.boolean(),
  type: z.enum(['string', 'integer', 'number', 'boolean']),
  min_length: z.int().nonnegative().optional(),
  max_length: z.int().nonnegative().max(1024).optional(),
  minimum: settingNumber.optional(),
  maximum: settingNumber.optional(),
  choices: z.array(settingScalar).max(16)
});

export type SdkConnectorField = z.infer<typeof fieldShape>;

export const sdkConnectorFieldSchema = fieldShape.refine((field) => {
  const { type, min_length, max_length, minimum, maximum, choices } = field;
  if (new Set(choices).size !== choices.length || !choices.every((choice) => acceptsSetting(field, choice))) return false;
  if (type === 'string') return min_length !== undefined && max_length !== undefined && min_length <= max_length &&
    minimum === undefined && maximum === undefined;
  if (min_length !== undefined || max_length !== undefined) return false;
  if (type === 'boolean') return minimum === undefined && maximum === undefined;
  if (type === 'integer' && [minimum, maximum].some((bound) => bound !== undefined && !Number.isSafeInteger(bound))) return false;
  return minimum === undefined || maximum === undefined || minimum <= maximum;
});

export const bindingBatchChangesSchema = configurationInputSchema.required().partial({ configuration: true }).extend({
  expected_active_revision_id: z.uuidv4(),
  http_targets: httpTargetChangesSchema,
  expected_http_versions: httpTargetVersionsSchema.optional()
}).refine(({ configuration, http_targets, expected_http_versions: versions = {} }) =>
  (configuration !== undefined || Object.keys(http_targets).length > 0) &&
  Object.keys(versions).every((id) => Object.hasOwn(http_targets, id)) &&
  Object.entries(http_targets).every(([id, change]) => change !== null || Object.hasOwn(versions, id))
);

export type SdkConfigurationChanges = z.infer<typeof bindingBatchChangesSchema>;

export function emptyTargetChanges(revision: string): Omit<SdkConfigurationChanges, 'configuration' | 'expected_revision'> {
  return { expected_active_revision_id: revision, http_targets: {} };
}

const sdkForm = z.strictObject({
  connection_test: z.boolean(),
  published: z.boolean(),
  http_authentication: sdkHttpAuthenticationSchema,
  fields: z.array(sdkConnectorFieldSchema.safeExtend({ writeOnly: z.literal(false) })).max(16),
  configuration: settingValues.nullable(),
  revision: z.string()
});

export function sdkConfigurationFor(id: string): z.ZodType<SdkConnectorConfiguration> {
  return configurationFor('sdk', id).safeExtend({
    resource: z.strictObject({ kind: z.literal('sdk'), id: z.uuid() }),
    available_actions: z.array(z.enum(['validate', 'save'])),
    published: z.boolean(),
    connection_test: z.boolean(),
    http_authentication: sdkHttpAuthenticationSchema
  }).strict().refine((form) => !form.connection_test || form.configured).transform((form): unknown => ({
    connection_test: form.connection_test,
    published: form.published,
    http_authentication: form.http_authentication,
    fields: Object.entries(form.schema.properties).map(([name, field]) => ({
      name, type: field.type, label: field.title, minimum: field.minimum, maximum: field.maximum, writeOnly: field.writeOnly, required: form.schema.required.includes(name),
      min_length: field.minLength, max_length: field.maxLength, choices: field.enum ?? []
    })),
    configuration: form.configured ? form.values : null,
    revision: form.revision
  })).pipe(sdkForm);
}

const sdkRuntimeDiagnosticSchema = z.enum([
  'ready', 'not_configured', 'missing_http_authentication', 'unchecked', 'rejected', 'unsupported_deployment', 'unsupported_inventory',
  'pinned_source_unavailable', 'temporarily_unavailable', 'preparation_failed'
]);

export const sdkRuntimeEligibilityErrorSchema = z.object({
  detail: z.object({ code: z.literal('sdk_runtime_not_eligible'), reason: sdkRuntimeDiagnosticSchema })
});

export const sdkConnectorRuntimeSchema = z.strictObject({
  supported: z.boolean(),
  published: z.boolean(),
  ready: z.boolean(),
  diagnostic: sdkRuntimeDiagnosticSchema,
  can_publish: z.boolean(),
  tools: z.array(z.strictObject({
    operation_name: z.string().min(1),
    enabled: z.boolean(),
    can_enable: z.boolean(),
    invocation_mode: invocationPolicyModeSchema,
    policy_revision: z.int().nonnegative()
  })).refine((tools) => new Set(tools.map((tool) => tool.operation_name)).size === tools.length)
});

export type SdkRuntimeDiagnostic = z.infer<typeof sdkRuntimeDiagnosticSchema>;
export type SdkConnectorRuntime = z.infer<typeof sdkConnectorRuntimeSchema>;
export type SdkConnectorSummary = z.infer<typeof sdkConnectorSummarySchema>;
export type SdkConnectorConfiguration = z.infer<typeof sdkForm>;
export type SdkConfigurationInput = z.infer<typeof configurationInputSchema>;
