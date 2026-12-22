import { z } from 'zod';
import { defaultMappings, mappingOverride } from '#lib/admin/system-settings/domain/provider-group-mappings.js';

export const referenceSchema = z.strictObject({
  interactionId: z.uuidv4().lowercase(),
  operation: z.enum(['delete_connector', 'delete_group', 'delete_namespace', 'delete_skill_source', 'delete_portable_target_binding', 'reset_provider_group_mappings']),
  mechanism: z.enum(['browser_review', 'embedded_review'])
});

export const inspectionSchema = referenceSchema.extend({
  operation: referenceSchema.shape.operation.optional()
}).refine(({ operation, mechanism }) => operation !== undefined || mechanism === 'browser_review');

export const decisionSchema = z.strictObject({ decision: z.enum(['approve', 'cancel']) });

const connector = z.strictObject({
  connector_kind: z.enum(['downstream_mcp', 'portable']),
  connector_id: z.string().regex(/\S/)
});

const portableId = /^portable:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;

export const prepareSchema = connector.refine(({ connector_kind, connector_id }): boolean =>
  connector_kind === 'portable'
    ? portableId.test(connector_id)
    : connector_id.trim() === connector_id && !connector_id.toLowerCase().startsWith('portable:') && !/\p{C}/u.test(connector_id));

const prepareGroupSchema = z.strictObject({
  operation: z.literal('delete_group'), group_id: z.string(), expected_revision: z.int().positive()
});

const prepareNamespaceSchema = z.strictObject({
  operation: z.literal('delete_namespace'), namespace_id: z.uuid(),
  expected_revision: z.int().positive(), expected_root_revision: z.int().positive()
});

const prepareSourceSchema = z.strictObject({
  operation: z.literal('delete_skill_source'), source_id: z.uuid(), expected_configuration_version: z.int().positive()
});

export const prepareActionSchema = z.discriminatedUnion('operation', [prepareGroupSchema, prepareNamespaceSchema, prepareSourceSchema]);
export type NamespaceDeletion = Readonly<z.infer<typeof prepareNamespaceSchema>>;
export type GroupDeletion = Readonly<z.infer<typeof prepareGroupSchema>>;
export type Preparation = z.infer<typeof mappingOverride> | z.infer<typeof prepareSchema> | Readonly<z.infer<typeof prepareActionSchema>>;

export const prepareResetSchema = z.strictObject({
  operation: z.literal('reset_provider_group_mappings'), expected_revision: mappingOverride.shape.revision
});
const resetRejection = z.literal('provider_group_mappings_revision_conflict');

const groupRejection = z.enum([
  'group_not_found', 'group_revision_conflict', 'group_mapped', 'group_in_use', 'group_deletion_check_unavailable'
]);

const namespaceRejection = z.enum([
  'namespace_not_found', 'namespace_revision_conflict', 'namespace_root_revision_conflict',
  'namespace_not_empty', 'namespace_active_uploads', 'namespace_unavailable'
]);

const sourceRejection = z.enum(['skill_source_not_found', 'skill_source_changed']);

export const conflictSchema = z.strictObject({
  detail: z.strictObject({ code: groupRejection.or(namespaceRejection).or(sourceRejection).or(resetRejection)
    .or(z.enum(['connector_has_grants', 'connector_changed', 'skill_source_deletion_unavailable'])) })
});

export const bindingRejection = z.enum(['portable_connector_not_found', 'portable_binding_changed']);
export const httpTargetId = z.string().regex(/^[a-z][a-z0-9_]{0,63}$/);
const binding = z.strictObject({
  connector: z.strictObject({ connector_kind: z.literal('portable'), connector_id: z.string().regex(portableId) }),
  target: z.strictObject({ kind: z.literal('http'), target_id: httpTargetId })
});

export const common = z.strictObject({
  interaction_id: z.uuidv4(),
  mechanism: referenceSchema.shape.mechanism,
  status: z.enum(['pending', 'completed', 'declined', 'cancelled', 'expired', 'stale', 'invalid', 'indeterminate']),
  expires_at: z.iso.datetime({ offset: true }).regex(/(?:Z|\+00:00)$/),
  consequences: z.array(z.string().regex(/\S/)).min(1).readonly(),
  mutation: z.enum(['not_started', 'completed', 'unknown']),
  next_action: z.enum(['await_decision', 'inspect_before_retry', 'new_request', 'none'])
});

export function validProgress(review: z.infer<typeof common> & { receipt?: unknown }): boolean {
  const { status, mutation, next_action, receipt } = review;
  if ('rejection' in review && status !== 'stale') return false;
  if (status === 'completed') return mutation === 'completed' && next_action === 'none' && !!receipt;
  if (receipt) return false;
  if (status === 'indeterminate') return mutation === 'unknown' && next_action === 'inspect_before_retry';
  return mutation === 'not_started' && next_action === (status === 'pending' ? 'await_decision' : 'new_request');
}

const reviewSchema = z.discriminatedUnion('operation', [
  common.extend({
    operation: prepareResetSchema.shape.operation,
    target: mappingOverride, receipt: defaultMappings.nullable(), rejection: resetRejection.optional()
  }),
  common.extend({
    operation: z.literal('delete_portable_target_binding'),
    rejection: bindingRejection.optional(),
    target: binding.extend({ active_revision_id: z.uuid().lowercase(), binding_version: z.uuid().lowercase() }),
    receipt: binding.extend({ deleted: z.literal(true) }).nullable()
  }),
  common.extend({
    operation: z.literal('delete_connector'),
    target: connector.extend({ display_name: z.string(), personal: z.boolean(), published: z.boolean() }),
    receipt: z.strictObject({ connector, deleted: z.literal(true) }).nullish().transform((value) => value ?? undefined)
  }),
  common.extend({
    operation: z.literal('delete_group'),
    rejection: groupRejection.optional(),
    target: z.strictObject({ group_id: z.string(), label: z.string(), revision: z.int().positive() }),
    receipt: z.strictObject({ group_id: z.string(), deleted: z.literal(true) }).nullable()
  }),
  common.extend({
    operation: z.literal('delete_namespace'),
    rejection: namespaceRejection.optional(),
    target: z.strictObject({
      namespace_id: z.uuid(), name: z.string(), revision: z.int().positive(), root_revision: z.int().positive()
    }),
    receipt: z.strictObject({ namespace_id: z.uuid(), deleted: z.literal(true) }).nullable()
  }),
  common.extend({
    operation: z.literal('delete_skill_source'),
    rejection: sourceRejection.optional(),
    target: z.strictObject({
      source_id: z.uuid(), name: z.string(), configuration_version: z.int().positive(),
      publication_version: z.int().nonnegative(), pending: z.uuid().or(z.literal('none')), grant_count: z.int().nonnegative()
    }),
    receipt: z.strictObject({ source_id: z.uuid(), deleted: z.literal(true) }).nullable()
  })
]).refine(validProgress).refine((review): boolean => {
  const { status, receipt, target, operation } = review;
  if (operation === 'reset_provider_group_mappings') return status !== 'stale' || !!review.rejection;
  if (operation === 'delete_skill_source' && status === 'stale' && !review.rejection) return false;
  if (!receipt) return true;
  if (operation === 'delete_portable_target_binding') return sameBinding(target, receipt);
  if (operation === 'delete_skill_source') return receipt.source_id === target.source_id;
  if (operation === 'delete_namespace') return receipt.namespace_id === target.namespace_id;
  return operation === 'delete_group' ? receipt.group_id === target.group_id : matchesTarget(target, receipt.connector);
});

function sameBinding(left: z.infer<typeof binding>, right: z.infer<typeof binding>): boolean {
  return left.connector.connector_id === right.connector.connector_id && left.target.target_id === right.target.target_id;
}

export type Inspection = z.infer<typeof inspectionSchema>;
export type Reference = z.infer<typeof referenceSchema>;
export type Decision = z.infer<typeof decisionSchema>['decision'];
export type Review = Readonly<z.infer<typeof reviewSchema>>;

export function matchesTarget(target: Review['target'], intended: Preparation | Review['target']): boolean {
  if ('mappings' in intended) {
    return 'mappings' in target && target.revision === intended.revision && target.mappings.length === intended.mappings.length
      && target.mappings.every(({ external_value, group_id }, index): boolean =>
        external_value === intended.mappings[index].external_value && group_id === intended.mappings[index].group_id);
  }
  if ('binding_version' in intended) {
    return 'binding_version' in target && sameBinding(target, intended)
      && target.active_revision_id === intended.active_revision_id && target.binding_version === intended.binding_version;
  }
  if ('source_id' in intended) {
    if (!('source_id' in target) || target.source_id !== intended.source_id) return false;
    if ('expected_configuration_version' in intended) return target.configuration_version === intended.expected_configuration_version;
    return target.configuration_version === intended.configuration_version && target.name === intended.name
      && target.publication_version === intended.publication_version && target.pending === intended.pending
      && target.grant_count === intended.grant_count;
  }
  if ('namespace_id' in intended) {
    return 'namespace_id' in target && target.namespace_id === intended.namespace_id
      && ('revision' in intended
        ? target.revision === intended.revision && target.root_revision === intended.root_revision && target.name === intended.name
        : target.revision === intended.expected_revision && target.root_revision === intended.expected_root_revision);
  }
  if ('group_id' in intended) {
    return 'group_id' in target && target.group_id === intended.group_id
      && ('revision' in intended ? target.revision === intended.revision && target.label === intended.label
        : target.revision === intended.expected_revision);
  }
  return 'connector_id' in target && target.connector_kind === intended.connector_kind && target.connector_id === intended.connector_id;
}

export function boundReview(reference: Inspection): typeof reviewSchema {
  return reviewSchema.refine((value): boolean => value.interaction_id === reference.interactionId
    && value.mechanism === reference.mechanism
    && (reference.operation ? value.operation === reference.operation : value.operation !== 'delete_connector'));
}

export function preparedReview(intended: Preparation): typeof reviewSchema {
  return reviewSchema.refine((value): boolean => value.status === 'pending'
    && value.mechanism === 'browser_review' && matchesTarget(value.target, intended));
}

export type PreparationResult = Review | z.infer<typeof defaultMappings>;

export interface WorkspaceReviews extends Reviews {
  prepare(target: Preparation, signal: AbortSignal): Promise<PreparationResult>;
}

export interface Reviews {
  inspect(reference: Inspection, signal: AbortSignal): Promise<Review>;
  decide(reference: Reference, decision: Decision, signal: AbortSignal): Promise<Review>;
}
