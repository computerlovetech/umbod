import { z } from 'zod';
import { settingValues } from '../../configuration-contract.js';
import { acceptsSetting } from '#lib/components/domains/connectors/sdk/configuration-draft.js';
import { sdkConnectorFieldSchema } from './schemas.js';
import { httpApprovals, httpLocations, httpProposals } from './http-setup-fields.js';

const targetProposals = z.strictObject({ ...httpProposals });

export const sdkSetupIdSchema = z.uuid();

export const sdkSetupProgressSchema = z.discriminatedUnion('status', [
  z.strictObject({
    status: z.literal('waiting_for_user'),
    published: z.boolean(),
    connector_id: z.uuid(),
    connector_name: z.string(),
    active_revision_id: z.uuid(),
    ...targetProposals.shape,
    configuration_fields: z.array(sdkConnectorFieldSchema).max(16),
    configuration: settingValues,
    expires_at: z.iso.datetime({ offset: true })
  }).refine(({ configuration_fields, configuration }) => {
    const fields = new Map(configuration_fields.map((field) => [field.name, field]));
    return fields.size === configuration_fields.length && Object.entries(configuration).every(([name, value]) => {
      const field = fields.get(name);
      return field !== undefined && acceptsSetting(field, value);
    });
  }),
  z.strictObject({
    status: z.literal('needs_attention'),
    reason: z.enum(['cancelled', 'expired', 'revision_changed', 'binding_changed', 'configuration_changed', 'connector_unavailable'])
  })
]);

export const sdkSetupReviewSchema = z.union([
  sdkSetupProgressSchema,
  z.strictObject({ status: z.literal('ready'), connector_id: z.uuid(), published: z.boolean() })
]);

export const sdkSetupApprovalSchema = z.strictObject({
  configuration: settingValues,
  ...httpApprovals
});

export const approvalLocationSchema = z.union([
  z.tuple([z.literal('body'), z.literal('configuration')]),
  ...httpLocations
]);

export type SdkSetupReview = z.infer<typeof sdkSetupReviewSchema>;
export type SdkSetupApproval = z.infer<typeof sdkSetupApprovalSchema>;
export type SdkSetupApprovalField = z.infer<typeof approvalLocationSchema>;

export function hasSetupTargets(review: Extract<SdkSetupReview, { status: 'waiting_for_user' }>): boolean {
  return targetProposals.keyof().options.some((field) => review[field].length > 0);
}
