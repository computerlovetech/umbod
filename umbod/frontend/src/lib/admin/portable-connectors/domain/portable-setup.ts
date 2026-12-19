import { z } from 'zod';
import { portableConnectorFieldSchema } from './schemas.js';
import { httpApprovals, httpLocations, httpProposals } from './http-setup-fields.js';

const targetProposals = z.strictObject({ ...httpProposals });

export const portableSetupIdSchema = z.uuid();

export const portableSetupReviewSchema = z.discriminatedUnion('status', [
  z.strictObject({
    status: z.literal('waiting_for_user'),
    connector_id: z.uuid(),
    connector_name: z.string(),
    active_revision_id: z.uuid(),
    ...targetProposals.shape,
    configuration_fields: z.array(portableConnectorFieldSchema.strict()),
    configuration: z.record(z.string(), z.string()),
    expires_at: z.iso.datetime({ offset: true })
  }),
  z.strictObject({ status: z.literal('ready'), connector_id: z.uuid() }),
  z.strictObject({
    status: z.literal('needs_attention'),
    reason: z.enum(['cancelled', 'expired', 'revision_changed', 'binding_changed', 'configuration_changed', 'connector_unavailable'])
  })
]);

export const portableSetupApprovalSchema = z.strictObject({
  configuration: z.record(z.string(), z.string()),
  ...httpApprovals
});

export const approvalLocationSchema = z.union([
  z.tuple([z.literal('body'), z.literal('configuration')]),
  ...httpLocations
]);

export type PortableSetupReview = z.infer<typeof portableSetupReviewSchema>;
export type PortableSetupApproval = z.infer<typeof portableSetupApprovalSchema>;
export type PortableSetupApprovalField = z.infer<typeof approvalLocationSchema>;

export function hasSetupTargets(review: Extract<PortableSetupReview, { status: 'waiting_for_user' }>): boolean {
  return targetProposals.keyof().options.some((field) => review[field].length > 0);
}
