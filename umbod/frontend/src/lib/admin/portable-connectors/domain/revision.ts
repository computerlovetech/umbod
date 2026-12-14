import { z } from 'zod';
import { nullishOptional } from '../../infrastructure/schema.js';
import { approvedHttpTargetSchema } from './http-authentication.js';
import { allowedAuthentication, httpAuthenticationTypeSchema, httpsOriginSchema, includesRequiredScopes, scopesSchema, slotSchema, targetRequirements, tokenEndpointSchema } from '#lib/portable-http.js';

const revisionId = z.uuidv4();

export const portableActiveRevisionSchema = z.strictObject({ active_revision_id: revisionId });

export const portableRevisionStatusSchema = z.strictObject({
  active_revision_id: revisionId,
  candidate_revision_id: revisionId.nullable(),
  published: z.boolean(),
  authoring_enabled: z.boolean()
}).refine(({ published, authoring_enabled, candidate_revision_id, active_revision_id }) =>
  candidate_revision_id === null || (published && authoring_enabled && candidate_revision_id !== active_revision_id)
);

export const portableRevisionPairSchema = z.strictObject({
  candidate_revision_id: revisionId,
  expected_active_revision_id: revisionId
});

const reviewId = z.string().regex(/^[0-9a-f]{64}$/);
const dependencyTarget = z.strictObject({
  target_id: slotSchema,
  description: z.string(),
  ...targetRequirements,
  token_endpoint: tokenEndpointSchema.nullish(),
  approved_scopes: scopesSchema.optional(),
  action: z.enum(['retain', 'configure', 'remove']),
  origin: httpsOriginSchema.nullable(),
  authentication_type: httpAuthenticationTypeSchema.nullable()
}).refine((target) => {
  const { action, origin, authentication_type, token_endpoint, approved_scopes } = target;
  if ((origin === null) !== (authentication_type === null)) return false;
  if (authentication_type === 'oauth2' ? !token_endpoint || !approved_scopes : token_endpoint || approved_scopes?.length) return false;
  const allowed = allowedAuthentication(target);
  if (!allowed.length || action !== 'retain') return allowed.length > 0;
  return !!authentication_type && allowed.includes(authentication_type) &&
    (authentication_type !== 'oauth2' || includesRequiredScopes(target, approved_scopes ?? []));
});

const operationRequest = z.strictObject({
  method: z.enum(['GET', 'HEAD', 'DELETE', 'POST', 'PUT', 'PATCH']),
  target: slotSchema,
  path: z.string().startsWith('/')
});
const operationChange = z.strictObject({
  name: z.string().min(1),
  before: operationRequest.nullable(),
  after: operationRequest.nullable()
}).refine(({ before, after }) => !!before || !!after);

const dependencies = z.strictObject({
  review_id: reviewId,
  raw_http: z.boolean(),
  operations: z.array(operationChange).refine((changes) => new Set(changes.map(({ name }) => name)).size === changes.length),
  targets: z.array(dependencyTarget).refine((targets) => new Set(targets.map(({ target_id }) => target_id)).size === targets.length)
});

export const portableRevisionApplySchema = z.union([
  portableRevisionPairSchema,
  portableRevisionPairSchema.extend({
    review_id: reviewId,
    http_authentication: z.record(slotSchema, approvedHttpTargetSchema)
  })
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
const toolFieldChange = z.discriminatedUnion('field', [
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
  'connector_identity_changed', 'operation_set_changed', 'unsupported_candidate_manifest', 'no_candidate_tools',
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

export const portableRevisionReportSchema = z.strictObject({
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
  dependencies: nullishOptional(dependencies),
  blockers: z.array(blocker),
  prompts: z.literal('unsupported'),
  resources: z.literal('unsupported'),
  runtime_checks: z.literal('not_run')
}).refine(({ configuration, blockers }) =>
  configuration.schema_changed === (configuration.saved_configuration !== 'not_required') ||
    (!configuration.schema_changed && configuration.saved_configuration === 'rejected' &&
      blockers.some(({ code }) => code === 'saved_configuration_rejected'))
).refine(({ tools, configuration, blockers }) =>
  blockers.length > 0 || (
    tools.removed.length === 0 &&
    (configuration.saved_configuration === 'retained' || configuration.saved_configuration === 'not_required')
  )
);

export const portableRevisionConflictSchema = z.object({
  detail: z.object({
    code: z.enum([
      'portable_active_revision_changed',
      'portable_candidate_already_active',
      'portable_revision_apply_not_eligible',
      'portable_revision_apply_state_changed',
      'portable_drafts_disabled',
      'portable_revision_apply_ask_policy'
    ])
  })
});

export const portableRevisionReceiptSchema = z.strictObject({
  connector_id: z.uuid(),
  previous_active_revision_id: revisionId,
  active_revision_id: revisionId
});

export type PortableActiveRevision = z.infer<typeof portableActiveRevisionSchema>;
export type PortableRevisionStatus = z.infer<typeof portableRevisionStatusSchema>;
export type PortableRevisionPair = Readonly<z.infer<typeof portableRevisionPairSchema>>;
export type PortableRevisionApply = z.infer<typeof portableRevisionApplySchema>;
export type PortableRevisionDependencies = z.infer<typeof dependencies>;
export type PortableRevisionReport = z.infer<typeof portableRevisionReportSchema>;
export type PortableRevisionReceipt = z.infer<typeof portableRevisionReceiptSchema>;
