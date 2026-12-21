import { z } from 'zod';

export const referenceSchema = z.strictObject({
  interactionId: z.uuidv4().lowercase(),
  operation: z.enum(['delete_connector', 'delete_group']),
  mechanism: z.enum(['browser_review', 'embedded_review'])
});

export const decisionSchema = z.strictObject({ decision: z.enum(['approve', 'cancel']) });

const connector = z.strictObject({
  connector_kind: z.enum(['downstream_mcp', 'portable']),
  connector_id: z.string().regex(/\S/)
});

export const prepareSchema = connector.refine(({ connector_kind, connector_id }): boolean =>
  connector_kind === 'portable'
    ? /^portable:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(connector_id)
    : connector_id.trim() === connector_id && !connector_id.toLowerCase().startsWith('portable:') && !/\p{C}/u.test(connector_id));

export const prepareGroupSchema = z.strictObject({
  operation: z.literal('delete_group'), group_id: z.string(), expected_revision: z.int().positive()
});

export type GroupDeletion = Readonly<z.infer<typeof prepareGroupSchema>>;
export type Preparation = z.infer<typeof prepareSchema> | GroupDeletion;

const groupRejection = z.enum([
  'group_not_found', 'group_revision_conflict', 'group_mapped', 'group_in_use', 'group_deletion_check_unavailable'
]);

export const conflictSchema = z.strictObject({
  detail: z.strictObject({ code: groupRejection.or(z.enum(['connector_has_grants', 'connector_changed'])) })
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
  })
]).refine((review): boolean => {
  const { status, mutation, next_action, receipt, target, operation } = review;
  if ('rejection' in review && status !== 'stale') return false;
  if (status === 'completed') {
    if (mutation !== 'completed' || next_action !== 'none' || !receipt) return false;
    return operation === 'delete_group' ? receipt.group_id === target.group_id : matchesTarget(target, receipt.connector);
  }
  if (receipt) return false;
  if (status === 'indeterminate') return mutation === 'unknown' && next_action === 'inspect_before_retry';
  if (mutation !== 'not_started') return false;
  if (status === 'pending') return next_action === 'await_decision';
  return next_action === 'new_request';
});

export type Reference = z.infer<typeof referenceSchema>;
export type Decision = z.infer<typeof decisionSchema>['decision'];
export type Review = Readonly<z.infer<typeof reviewSchema>>;

export function matchesTarget(target: Review['target'], intended: Preparation | Review['target']): boolean {
  if ('group_id' in intended) {
    return 'group_id' in target && target.group_id === intended.group_id
      && target.revision === ('revision' in intended ? intended.revision : intended.expected_revision);
  }
  return 'connector_id' in target && target.connector_kind === intended.connector_kind && target.connector_id === intended.connector_id;
}

export function boundReview(reference: Reference): typeof reviewSchema {
  return reviewSchema.refine((value): boolean => value.interaction_id === reference.interactionId
    && value.operation === reference.operation && value.mechanism === reference.mechanism);
}

export function preparedReview(intended: Preparation): typeof reviewSchema {
  return reviewSchema.refine((value): boolean => value.status === 'pending'
    && value.mechanism === 'browser_review' && matchesTarget(value.target, intended));
}

export interface WorkspaceReviews extends Reviews {
  prepare(target: Preparation, signal: AbortSignal): Promise<Review>;
}

export interface Reviews {
  inspect(reference: Reference, signal: AbortSignal): Promise<Review>;
  decide(reference: Reference, decision: Decision, signal: AbortSignal): Promise<Review>;
}
