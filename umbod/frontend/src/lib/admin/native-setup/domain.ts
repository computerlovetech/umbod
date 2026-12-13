import { z } from 'zod';
import { connectorConfigurationApiFieldSchema } from '../connectors.js';

export const nativeSetupId = z.uuid();
const fieldSchema = connectorConfigurationApiFieldSchema.extend({
  name: z.string().min(1),
  type: z.enum(['string', 'integer', 'number', 'boolean'])
}).strict();

const pendingSchema = z.strictObject({
  status: z.literal('waiting_for_user'),
  setup_id: nativeSetupId,
  expires_at: z.iso.datetime({ offset: true }),
  connector_id: z.string().min(1),
  connector_name: z.string(),
  fields: z.array(fieldSchema),
  settings: z.record(z.string(), z.string()),
  configuration_saved: z.boolean()
}).refine(({ fields, settings }) => {
  const names = new Set(fields.map((field) => field.name));
  const visible = new Set(fields.filter((field) => !field.secret).map((field) => field.name));
  return names.size === fields.length && Object.keys(settings).every((name) => visible.has(name));
});

export const nativeReviewSchema = z.discriminatedUnion('status', [
  pendingSchema,
  z.strictObject({ status: z.literal('ready'), connector_id: z.string().min(1) }),
  z.strictObject({
    status: z.literal('needs_attention'),
    reason: z.enum(['cancelled', 'expired', 'configuration_changed', 'connector_unavailable'])
  })
]);

export const approvalSchema = z.strictObject({ settings: z.record(z.string(), z.string()) });
export const freshCredentialsSchema = z.object({ detail: z.literal('fresh_credentials_required') });

export type NativeField = z.infer<typeof fieldSchema>;
export type NativePending = z.infer<typeof pendingSchema>;
export type NativeReview = z.infer<typeof nativeReviewSchema>;
export type NativeApproval = z.infer<typeof approvalSchema>;
