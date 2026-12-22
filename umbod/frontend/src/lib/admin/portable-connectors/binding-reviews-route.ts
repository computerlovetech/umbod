import { z } from 'zod';
import { bindingBatchReviewSchema, matchesBindingBatch, type BindingBatchReview } from '#lib/components/deletion-review/domain/binding-batch.js';
import type { Transport } from '../infrastructure/transport.js';
import { credentialFailure } from './credential-failure.js';
import { bindingBatchChangesSchema, type PortableConfigurationChanges } from './domain/schemas.js';
import type { BindingReviews } from './port.js';

const root = '/admin/action-reviews';
const command = { connector_id: z.uuid().lowercase(), changes: bindingBatchChangesSchema };
const prepare = z.strictObject({ operation: z.literal('save_portable_bindings'), ...command });
const decision = z.discriminatedUnion('decision', [
  z.strictObject({ decision: z.literal('cancel') }),
  z.strictObject({ decision: z.literal('approve'), ...command })
]);
const privacy = { privateSameOrigin: true, expectedStatus: 200 } as const;

function path(id: string): string {
  return `${root}/${z.uuidv4().lowercase().parse(id)}/portable-bindings`;
}

export class BindingReviewsRoute implements BindingReviews {
  constructor(private readonly transport: Transport) {}

  prepare(id: string, changes: PortableConfigurationChanges, signal: AbortSignal): Promise<BindingBatchReview> {
    const value = { operation: 'save_portable_bindings', connector_id: id, changes };
    return this.transport.request({
      ...privacy, method: 'POST', path: `${root}/portable-bindings`, signal,
      requestBody: { kind: 'json', schema: prepare, value },
      outputSchema: bindingBatchReviewSchema.refine((review) => review.status === 'pending' && matchesBindingBatch(review, id, changes))
    }).catch(credentialFailure);
  }

  async inspect(interaction: string, signal: AbortSignal): Promise<BindingBatchReview> {
    return this.transport.request({
      ...privacy, method: 'GET', path: path(interaction), signal,
      outputSchema: bindingBatchReviewSchema.refine((review) => review.interaction_id === interaction)
    }).catch(credentialFailure);
  }

  async decide(review: BindingBatchReview, changes: PortableConfigurationChanges | 'cancel', signal: AbortSignal): Promise<BindingBatchReview> {
    const value = changes === 'cancel' ? { decision: 'cancel' }
      : { decision: 'approve', connector_id: review.target.connector_id, changes };
    return this.transport.request({
      ...privacy, method: 'POST', path: path(review.interaction_id), signal,
      requestBody: { kind: 'json', schema: decision, value },
      outputSchema: bindingBatchReviewSchema.refine((result) => result.interaction_id === review.interaction_id &&
        JSON.stringify(result.target) === JSON.stringify(review.target))
    }).catch(credentialFailure);
  }
}
