import { z } from 'zod';

export const referenceSchema = z.strictObject({
  interactionId: z.uuidv4().lowercase(),
  operation: z.enum(['delete_connector', 'delete_group', 'delete_namespace']),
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

export const prepareSchema = connector.refine(({ connector_kind, connector_id }): boolean =>
  connector_kind === 'portable'
    ? /^portable:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(connector_id)
    : connector_id.trim() === connector_id && !connector_id.toLowerCase().startsWith('portable:') && !/\p{C}/u.test(connector_id));

const prepareGroupSchema = z.strictObject({
  operation: z.literal('delete_group'), group_id: z.string(), expected_revision: z.int().positive()
});

const prepareNamespaceSchema = z.strictObject({
  operation: z.literal('delete_namespace'), namespace_id: z.uuid(),
  expected_revision: z.int().positive(), expected_root_revision: z.int().positive()
});

export const prepareActionSchema = z.discriminatedUnion('operation', [prepareGroupSchema, prepareNamespaceSchema]);
export type NamespaceDeletion = Readonly<z.infer<typeof prepareNamespaceSchema>>;
export type GroupDeletion = Readonly<z.infer<typeof prepareGroupSchema>>;
export type Preparation = z.infer<typeof prepareSchema> | GroupDeletion | NamespaceDeletion;

const groupRejection = z.enum([
  'group_not_found', 'group_revision_conflict', 'group_mapped', 'group_in_use', 'group_deletion_check_unavailable'
]);

const namespaceRejection = z.enum([
  'namespace_not_found', 'namespace_revision_conflict', 'namespace_root_revision_conflict',
  'namespace_not_empty', 'namespace_active_uploads', 'namespace_unavailable'
]);

export const conflictSchema = z.strictObject({
  detail: z.strictObject({ code: groupRejection.or(namespaceRejection).or(z.enum(['connector_has_grants', 'connector_changed'])) })
});

const common = z.strictObject({
  interaction_id: z.uuidv4(),
  mechanism: referenceSchema.shape.mechanism,
  status: z.enum(['pending', 'completed', 'declined', 'cancelled', 'expired', 'stale', 'invalid', 'indeterminate']),
  expires_at: z.iso.datetime({ offset: true }).regex(/(?:Z|\+00:00)$/),
  consequences: z.array(z.string().regex(/\S/)).min(1).readonly(),
  mutation: z.enum(['not_started', 'completed', 'unknown']),
  next_action: z.enum(['await_decision', 'inspect_before_retry', 'new_request', 'none'])
});

const reviewSchema = z.discriminatedUnion('operation', [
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
  })
]).refine((review): boolean => {
  const { status, mutation, next_action, receipt, target, operation } = review;
  if ('rejection' in review && status !== 'stale') return false;
  if (status === 'completed') {
    if (mutation !== 'completed' || next_action !== 'none' || !receipt) return false;
    if (operation === 'delete_namespace') return receipt.namespace_id === target.namespace_id;
    return operation === 'delete_group' ? receipt.group_id === target.group_id : matchesTarget(target, receipt.connector);
  }
  if (receipt) return false;
  if (status === 'indeterminate') return mutation === 'unknown' && next_action === 'inspect_before_retry';
  if (mutation !== 'not_started') return false;
  if (status === 'pending') return next_action === 'await_decision';
  return next_action === 'new_request';
});

export type Inspection = z.infer<typeof inspectionSchema>;
export type Reference = z.infer<typeof referenceSchema>;
export type Decision = z.infer<typeof decisionSchema>['decision'];
export type Review = Readonly<z.infer<typeof reviewSchema>>;

export function matchesTarget(target: Review['target'], intended: Preparation | Review['target']): boolean {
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

export interface WorkspaceReviews extends Reviews {
  prepare(target: Preparation, signal: AbortSignal): Promise<Review>;
}

export interface Reviews {
  inspect(reference: Inspection, signal: AbortSignal): Promise<Review>;
  decide(reference: Reference, decision: Decision, signal: AbortSignal): Promise<Review>;
}
