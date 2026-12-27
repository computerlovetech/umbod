import { z } from 'zod';
import { connectorTargetSchema } from './connector-target';

export const checkUnavailableSchema = z.object({
  detail: z.object({ code: z.enum(['configuration_unavailable', 'sdk_runtime_unavailable']) })
});

export const approvalUnavailableSchema = z.union([
  checkUnavailableSchema,
  z.object({ detail: z.object({ code: z.literal('connector_setup_unavailable') }) })
]);

export const freshCredentialsRequiredSchema = z.object({
  detail: z.object({ code: z.literal('fresh_credentials_required') })
});

const revision = z.string().regex(/^[0-9a-f]{64}$/);
const fieldName = z.string().min(1).refine((name) =>
  !name.startsWith('__') && !['constructor', 'prototype', 'connectorId'].includes(name) && !name.includes(',')
);

const scalar = z.union([z.string(), z.boolean(), z.number()]);
type Scalar = z.infer<typeof scalar>;

export function publicSettingText(text: string): boolean {
  const compact = text.toLowerCase().replace(/[^a-z0-9]/g, '');
  return !/accesskey|apikey|authentication|authorization|bearer|credential|passphrase|password|passwd|privatekey|secret|signingkey|token/.test(compact);
}

export const settingName = fieldName.regex(/^[A-Za-z][A-Za-z0-9_-]{0,47}$/).refine(publicSettingText);
export const settingNumber = z.number().refine((value) => !Object.is(value, -0) && (!Number.isInteger(value) || Number.isSafeInteger(value)));
export const settingScalar = z.union([
  z.string().refine((value) => !/[\r\n]/.test(value) && [...value].length <= 1024), z.boolean(), settingNumber
]);
export const settingValues = z.record(settingName, settingScalar).refine((values) => Object.keys(values).length <= 16);
export const configurationInputSchema = z.strictObject({ configuration: settingValues, expected_revision: revision.optional() });
export const connectionTestInput = z.strictObject({ expected_revision: revision });

const propertyShape = z.strictObject({
  type: z.enum(['string', 'integer', 'number', 'boolean']),
  title: z.string().min(1),
  writeOnly: z.boolean(),
  description: z.string().optional(),
  minLength: z.int().nonnegative().optional(),
  maxLength: z.int().nonnegative().optional(),
  enum: z.array(scalar).min(1).optional(),
  format: z.literal('uri').optional(),
  minimum: z.number().optional(),
  maximum: z.number().optional()
});

type Property = z.infer<typeof propertyShape>;

function accepted(field: Property, value: Scalar): boolean {
  if (field.writeOnly || field.enum && !field.enum.includes(value)) return false;
  if (field.type === 'boolean') return typeof value === 'boolean';
  if (field.type === 'string') {
    if (typeof value !== 'string') return false;
    const length = [...value].length;
    return length >= (field.minLength ?? 0) && length <= (field.maxLength ?? Infinity)
      && (!field.format || z.url().safeParse(value).success);
  }
  return typeof value === 'number' && (field.type === 'number' || Number.isSafeInteger(value))
    && value >= (field.minimum ?? -Infinity) && value <= (field.maximum ?? Infinity);
}

const property = propertyShape.refine((field) => {
  const { minLength: min = 0, maxLength: max = Infinity, enum: choices = [] } = field;
  if (field.type !== 'string' && (field.writeOnly || field.format ||
    field.minLength !== undefined || field.maxLength !== undefined)) return false;
  if (field.type !== 'integer' && field.type !== 'number' && [field.minimum, field.maximum].some((value) => value !== undefined)) return false;
  return min <= max && new Set(choices).size === choices.length &&
    choices.every((value) => accepted(field, value));
});

const configurationSchema = z.strictObject({
  type: z.literal('object'),
  additionalProperties: z.literal(false),
  required: z.array(fieldName),
  properties: z.record(fieldName, property)
});

const configurationDocument = z.object({
  resource: connectorTargetSchema.strip(),
  display_name: z.string().min(1),
  description: z.string(),
  configured: z.boolean(),
  schema: configurationSchema,
  values: z.record(fieldName, scalar),
  configured_secrets: z.array(fieldName),
  available_actions: z.array(z.string().min(1)).transform((actions) =>
    actions.filter((action) => action === 'save' || action === 'validate')
  ),
  revision: revision.optional()
}).refine(({ resource, configured, schema, values, configured_secrets: secrets, available_actions: actions, revision }) => {
  const downstream = resource.kind === 'downstream_mcp';
  if (!actions.includes('save') || actions.includes('validate') === downstream || downstream === Boolean(revision)) return false;
  if (!configured && (secrets.length || Object.keys(values).length)) return false;
  if ([actions, secrets, schema.required].some((list) => new Set(list).size !== list.length)) return false;
  if (secrets.some((name) => !Object.hasOwn(schema.properties, name) || !schema.properties[name].writeOnly)) return false;
  if (!schema.required.every((name) => Object.hasOwn(schema.properties, name)
    && (!configured || Object.hasOwn(values, name) || secrets.includes(name)))) return false;
  if (!Object.entries(values).every(([name, value]) => Object.hasOwn(schema.properties, name)
    && accepted(schema.properties[name], value))) return false;
  if (resource.kind === 'sdk') {
    return Object.values(schema.properties).every((field) => !field.writeOnly && !field.format);
  }
  return configured && Object.entries(schema.properties).every(([name, field]) =>
    field.type === 'string' && field.writeOnly === (name === 'bearer_token')) && schema.properties.bearer_token?.writeOnly &&
    secrets.includes('bearer_token') === (values.auth_mode === 'static_bearer');
});

export function configurationFor(kind: z.infer<typeof connectorTargetSchema>['kind'], id: string): typeof configurationDocument {
  return configurationDocument.refine((form) => form.resource.id === id && form.resource.kind === kind);
}
