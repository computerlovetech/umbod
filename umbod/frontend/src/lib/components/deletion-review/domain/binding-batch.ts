import { z } from 'zod';
import type { SdkConfigurationChanges } from '#lib/admin/sdk-connectors/domain/schemas.js';
import { bindingRejection, common, httpTargetId, validProgress } from './review.js';

const ids = z.array(httpTargetId).max(16).refine((values): boolean =>
  values.every((id, index) => !index || values[index - 1] < id));

const summary = z.strictObject({
  connector_id: z.uuid().lowercase(),
  active_revision_id: z.uuid().lowercase(),
  removed: ids.readonly(),
  updated: ids.readonly(),
  settings: z.enum(['unchanged', 'replace'])
}).refine(({ removed, updated, settings }): boolean =>
  (settings === 'replace' || removed.length + updated.length > 0) &&
  removed.length + updated.length <= 16 && removed.every((id) => !updated.includes(id)));

export const bindingBatchReviewSchema = common.extend({
  operation: z.literal('save_sdk_bindings'),
  mechanism: z.literal('browser_review'),
  rejection: bindingRejection.optional(),
  target: summary,
  receipt: summary.safeExtend({ saved: z.literal(true) }).nullable()
}).refine(validProgress).refine(({ target, receipt }): boolean =>
  !receipt || (target.connector_id === receipt.connector_id && target.active_revision_id === receipt.active_revision_id
    && target.settings === receipt.settings && target.removed.join() === receipt.removed.join()
    && target.updated.join() === receipt.updated.join()));

export type BindingBatchReview = Readonly<z.infer<typeof bindingBatchReviewSchema>>;

export function matchesBindingBatch(
  { target }: BindingBatchReview, connectorId: string, changes: SdkConfigurationChanges
): boolean {
  const { http_targets: edits } = changes;
  return target.connector_id === connectorId && target.active_revision_id === changes.expected_active_revision_id
    && target.settings === (changes.configuration === undefined ? 'unchanged' : 'replace')
    && target.removed.length + target.updated.length === Object.keys(edits).length
    && target.removed.every((id) => edits[id] === null)
    && target.updated.every((id) => Object.hasOwn(edits, id) && edits[id] != null);
}
