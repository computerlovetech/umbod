import { z } from 'zod';
import { nullishOptional } from '../../infrastructure/schema.js';
import { httpDependencies, httpReplacements } from './http-revision.js';
import { installationSchema } from './schemas.js';

const revisionId = z.uuidv4();
const reviewId = z.string().regex(/^[0-9a-f]{64}$/);
const revisionDependencies = z.strictObject({ review_id: reviewId, ...httpDependencies });

export const sdkActiveRevisionSchema = z.strictObject({ active_revision_id: revisionId });

const revisionStatus = z.strictObject({
  active_revision_id: revisionId,
  candidate_revision_id: revisionId.nullable(),
  published: z.boolean(),
  authoring_enabled: z.boolean(),
  installation: installationSchema
});

export const sdkRevisionStatusSchema = revisionStatus.refine((status): boolean => {
  const { installation, published, authoring_enabled, candidate_revision_id, active_revision_id } = status;
  if (candidate_revision_id === null) return true;
  if (candidate_revision_id === active_revision_id) return false;
  return installation ? installation.delivery_status === 'pending' : published && authoring_enabled;
});

export const sdkRevisionPairSchema = z.strictObject({
  candidate_revision_id: revisionId,
  expected_active_revision_id: revisionId
});

export const sdkRevisionPinSchema = sdkRevisionPairSchema.extend({
  connector: z.uuid(),
  review_id: reviewId
}).refine(({ expected_active_revision_id, candidate_revision_id }) =>
  expected_active_revision_id !== candidate_revision_id
).readonly();

export type SdkRevisionPin = z.infer<typeof sdkRevisionPinSchema>;

export const sdkRevisionApplySchema = z.union([
  sdkRevisionPairSchema,
  sdkRevisionPairSchema.extend({ review_id: reviewId, ...httpReplacements })
]);

type JsonValue = z.infer<ReturnType<typeof z.json>>;

function isJsonObject(value: unknown): value is Record<string, JsonValue> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const prototype: unknown = Object.getPrototypeOf(value);
  return (prototype === Object.prototype || prototype === null) && Object.values(value).every(isJsonValue);
}

function isJsonValue(value: unknown): value is JsonValue {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return true;
  if (typeof value === 'number') return Number.isFinite(value);
  return Array.isArray(value) ? value.every(isJsonValue) : isJsonObject(value);
}

const jsonObject = z.custom<Record<string, JsonValue>>(isJsonObject, 'Expected a JSON object');
const prompt = z.strictObject({
  name: z.string().min(1), description: z.string(), input_schema: jsonObject, handler_id: z.string().min(1)
});
const resource = prompt.extend({ uri_template: z.string().min(1) });
const promptFields = z.enum(['description', 'input_schema', 'handler_id']);

type Declaration = z.infer<typeof prompt> | z.infer<typeof resource>;

function identity(item: Declaration): string {
  return 'uri_template' in item ? item.uri_template : item.name;
}

function consistentComparison(comparison: {
  added: Declaration[];
  removed: Declaration[];
  changed: { before: Declaration; after: Declaration; fields: string[] }[];
}): boolean {
  const { added, removed, changed } = comparison;
  const keys = [...added, ...removed, ...changed.map((item) => item.before)].map(identity);
  return new Set(keys).size === keys.length && changed.every(({ before, after, fields }) =>
    identity(before) === identity(after) && new Set(fields).size === fields.length);
}

const toolFieldChange = z.discriminatedUnion('field', [
  z.strictObject({ field: z.literal('upload'), before: z.string(), after: z.string() }),
  z.strictObject({ field: z.literal('description'), before: z.string(), after: z.string() }),
  z.strictObject({ field: z.literal('input_schema'), before: jsonObject, after: jsonObject }),
  z.strictObject({ field: z.literal('output_schema'), before: jsonObject.nullable(), after: jsonObject.nullable() })
]);
const operationName = z.string();
const toolChange = z.strictObject({
  operation_name: operationName,
  fields: z.array(toolFieldChange).min(1).refine((fields) =>
    new Set(fields.map(({ field }) => field)).size === fields.length)
});

const contractBlockers = z.enum([
  'connector_identity_changed', 'operation_set_changed', 'unsupported_candidate_manifest',
  'unsupported_baseline_configuration_schema', 'unsupported_candidate_configuration_schema',
  'unsupported_candidate_runtime_configuration_schema', 'unsaved_configuration', 'saved_configuration_rejected'
]);
const toolBlockers = z.enum([
  'unsupported_operation_name', 'unsupported_input_schema', 'unsupported_output_schema', 'ask_policy'
]);
const blocker = z.union([
  z.strictObject({ code: contractBlockers, operation_name: z.null().nullish().transform(() => undefined) }),
  z.strictObject({ code: toolBlockers, operation_name: operationName })
]);

export const sdkRevisionReportSchema = z.strictObject({
  active_revision_id: revisionId,
  candidate_revision_id: revisionId,
  tools: z.strictObject({
    added: z.array(operationName),
    removed: z.array(operationName),
    changed: z.array(toolChange)
  }).refine(({ added, removed, changed }) =>
    new Set([...added, ...removed, ...changed.map(({ operation_name }) => operation_name)]).size ===
      added.length + removed.length + changed.length
  ),
  configuration: z.strictObject({
    schema_changed: z.boolean(),
    saved_configuration: z.enum(['not_required', 'retained', 'unsaved', 'rejected', 'not_checkable'])
  }),
  dependencies: nullishOptional(revisionDependencies),
  blockers: z.array(blocker),
  prompts: z.strictObject({
    added: z.array(prompt), removed: z.array(prompt),
    changed: z.array(z.strictObject({ before: prompt, after: prompt, fields: z.array(promptFields).min(1) }))
  }).refine(consistentComparison),
  resources: z.strictObject({
    added: z.array(resource), removed: z.array(resource),
    changed: z.array(z.strictObject({ before: resource, after: resource, fields: z.array(promptFields.or(z.literal('name'))).min(1) }))
  }).refine(consistentComparison),
  connection_test: z.strictObject({ before: z.string(), after: z.string() }),
  runtime_checks: z.literal('not_run')
}).refine(({ configuration, blockers }) =>
  configuration.schema_changed === (configuration.saved_configuration !== 'not_required') ||
    (!configuration.schema_changed && configuration.saved_configuration === 'rejected' &&
      blockers.some(({ code }) => code === 'saved_configuration_rejected'))
).refine(({ tools, prompts, resources, configuration, blockers }) =>
  blockers.length > 0 || (
    tools.removed.length === 0 && prompts.removed.length === 0 && resources.removed.length === 0 &&
    (configuration.saved_configuration === 'retained' || configuration.saved_configuration === 'not_required')
  )
);

export const sdkRevisionConflictSchema = z.object({
  detail: z.object({
    code: z.enum([
      'sdk_active_revision_changed',
      'sdk_candidate_already_active',
      'sdk_revision_apply_not_eligible',
      'sdk_revision_apply_state_changed',
      'sdk_drafts_disabled',
      'sdk_revision_apply_ask_policy'
    ])
  })
});

export const sdkRevisionReceiptSchema = z.strictObject({
  connector_id: z.uuid(),
  previous_active_revision_id: revisionId,
  active_revision_id: revisionId
});

export type SdkActiveRevision = z.infer<typeof sdkActiveRevisionSchema>;
export type SdkRevisionStatus = z.infer<typeof sdkRevisionStatusSchema>;
export type SdkRevisionPair = Readonly<z.infer<typeof sdkRevisionPairSchema>>;
export type SdkRevisionApply = z.infer<typeof sdkRevisionApplySchema>;
export type SdkRevisionDependencies = z.infer<typeof revisionDependencies>;
export type SdkRevisionReport = z.infer<typeof sdkRevisionReportSchema>;
export type SdkRevisionReceipt = z.infer<typeof sdkRevisionReceiptSchema>;
