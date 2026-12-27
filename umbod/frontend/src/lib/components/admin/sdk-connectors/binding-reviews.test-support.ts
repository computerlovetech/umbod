import { vi } from 'vitest';
import type { SdkConnectors } from '#lib/admin/sdk-connectors/port.js';
import type { BindingBatchReview } from '#lib/components/deletion-review/domain/binding-batch.js';

export function completed(review: BindingBatchReview): BindingBatchReview {
  return { ...review, status: 'completed', mutation: 'completed', next_action: 'none', receipt: { ...review.target, saved: true } };
}

export function reviewApi(): {
  prepare: ReturnType<typeof vi.fn<SdkConnectors['bindingReviews']['prepare']>>;
  inspect: ReturnType<typeof vi.fn<SdkConnectors['bindingReviews']['inspect']>>;
  decide: ReturnType<typeof vi.fn<SdkConnectors['bindingReviews']['decide']>>;
} {
  return {
    prepare: vi.fn<SdkConnectors['bindingReviews']['prepare']>((connector_id, changes) => Promise.resolve<BindingBatchReview>({
      interaction_id: crypto.randomUUID(), expires_at: new Date(Date.now() + 300000).toISOString(),
      operation: 'save_sdk_bindings', mechanism: 'browser_review',
      consequences: [
        ...(Object.values(changes.http_targets).includes(null) ? [
          'This permanently removes the saved HTTP destination and any credentials from Umbod. It does not revoke them at the provider.',
          'The connector will not be ready until all removed bindings are configured again.'
        ] : ['Update configuration.']),
        'Target declarations and publication are unchanged.'
      ],
      status: 'pending', mutation: 'not_started', next_action: 'await_decision', receipt: null,
      target: {
        connector_id, active_revision_id: changes.expected_active_revision_id,
        removed: Object.keys(changes.http_targets).filter((id) => !changes.http_targets[id]).sort(),
        updated: Object.keys(changes.http_targets).filter((id) => changes.http_targets[id]).sort(),
        settings: changes.configuration === undefined ? 'unchanged' : 'replace'
      }
    })),
    inspect: vi.fn<SdkConnectors['bindingReviews']['inspect']>().mockRejectedValue(new Error('Unavailable')),
    decide: vi.fn<SdkConnectors['bindingReviews']['decide']>((review, changes) => Promise.resolve<BindingBatchReview>(changes === 'cancel'
      ? { ...review, status: 'cancelled', mutation: 'not_started', next_action: 'new_request' } : completed(review)))
  };
}
