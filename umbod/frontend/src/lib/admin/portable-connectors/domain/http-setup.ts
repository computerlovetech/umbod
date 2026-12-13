import { z } from 'zod';
import { portableConnectorFieldSchema, portableConfigurationInputSchema } from './schemas.js';
import { bearerTokenSchema, httpAuthenticationTypeSchema, httpsOriginSchema } from './http-authentication.js';

export const httpSetupIdSchema = z.uuid();

export const httpSetupReviewSchema = z.discriminatedUnion('status', [
  z.strictObject({
    status: z.literal('waiting_for_user'),
    connector_id: z.uuid(),
    connector_name: z.string(),
    active_revision_id: z.uuid(),
    target_id: z.string(),
    description: z.string(),
    origin: httpsOriginSchema,
    authentication_type: httpAuthenticationTypeSchema,
    configuration_fields: z.array(portableConnectorFieldSchema.strict()),
    configuration: z.record(z.string(), z.string()),
    expires_at: z.iso.datetime({ offset: true })
  }),
  z.strictObject({ status: z.literal('ready'), connector_id: z.uuid() }),
  z.strictObject({
    status: z.literal('needs_attention'),
    reason: z.enum(['cancelled', 'expired', 'revision_changed', 'binding_changed', 'connector_unavailable'])
  })
]);

const configuration = portableConfigurationInputSchema.shape.configuration.optional();

export const httpSetupApprovalSchema = z.discriminatedUnion('authentication_type', [
  z.strictObject({ origin: httpsOriginSchema, authentication_type: z.literal('none'), configuration }),
  z.strictObject({ origin: httpsOriginSchema, authentication_type: z.literal('bearer'), bearer_token: bearerTokenSchema, configuration })
]);

export type HttpSetupReview = z.infer<typeof httpSetupReviewSchema>;
export type HttpSetupApproval = z.infer<typeof httpSetupApprovalSchema>;
export type HttpSetupApprovalField = 'origin' | 'authentication_type' | 'bearer_token';
