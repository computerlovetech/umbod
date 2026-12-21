import { z } from 'zod';

export const referenceSchema = z.strictObject({
  interactionId: z.uuidv4(),
  mechanism: z.enum(['browser_review', 'embedded_review'])
});

export const decisionSchema = z.strictObject({ decision: z.enum(['approve', 'cancel']) });

const connector = z.strictObject({
  connector_kind: z.enum(['downstream_mcp', 'portable']),
  connector_id: z.string().regex(/\S/)
});

export type Connector = z.infer<typeof connector>;

export const prepareSchema = connector.refine(({ connector_kind, connector_id }): boolean =>
  connector_kind === 'portable'
    ? /^portable:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(connector_id)
    : connector_id.trim() === connector_id && !connector_id.toLowerCase().startsWith('portable:') && !/\p{C}/u.test(connector_id));

export const conflictSchema = z.strictObject({
  detail: z.strictObject({ code: z.enum(['connector_has_grants', 'connector_changed']) })
});

export function matchesConnector(target: Connector, intended: Connector): boolean {
  return target.connector_kind === intended.connector_kind && target.connector_id === intended.connector_id;
}

const receipt = z.strictObject({ connector, deleted: z.literal(true) });

const reviewSchema = z.strictObject({
  interaction_id: z.uuidv4(),
  operation: z.literal('delete_connector'),
  mechanism: referenceSchema.shape.mechanism,
  status: z.enum(['pending', 'completed', 'declined', 'cancelled', 'expired', 'stale', 'invalid', 'indeterminate']),
  expires_at: z.iso.datetime({ offset: true }).regex(/(?:Z|\+00:00)$/),
  target: connector.extend({ display_name: z.string(), personal: z.boolean(), published: z.boolean() }),
  consequences: z.array(z.string().regex(/\S/)).min(1).readonly(),
  mutation: z.enum(['not_started', 'completed', 'unknown']),
  next_action: z.enum(['await_decision', 'inspect_before_retry', 'new_request', 'none']),
  receipt: receipt.nullish().transform((value) => value ?? undefined)
}).refine((review): boolean => {
  const { status, mutation, next_action, receipt, target } = review;
  if (status === 'completed') {
    return mutation === 'completed' && next_action === 'none' && !!receipt && matchesConnector(receipt.connector, target);
  }
  if (receipt) return false;
  if (status === 'indeterminate') return mutation === 'unknown';
  if (mutation !== 'not_started') return false;
  return status !== 'pending' || next_action === 'await_decision';
});

export type Reference = z.infer<typeof referenceSchema>;
export type Decision = z.infer<typeof decisionSchema>['decision'];
export type Review = Readonly<z.infer<typeof reviewSchema>>;

export function boundReview(reference: Reference): typeof reviewSchema {
  return reviewSchema.refine((value): boolean => value.interaction_id === reference.interactionId
    && value.mechanism === reference.mechanism);
}

export function preparedReview(intended: Connector): typeof reviewSchema {
  return reviewSchema.refine((value): boolean => value.status === 'pending'
    && value.mechanism === 'browser_review' && matchesConnector(value.target, intended));
}

export interface WorkspaceReviews extends Reviews {
  prepare(target: Connector, signal: AbortSignal): Promise<Review>;
}

export interface Reviews {
  inspect(reference: Reference, signal: AbortSignal): Promise<Review>;
  decide(reference: Reference, decision: Decision, signal: AbortSignal): Promise<Review>;
}
