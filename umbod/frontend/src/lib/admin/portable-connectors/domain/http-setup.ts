import { z } from 'zod';
import { portableConnectorFieldSchema, portableConfigurationInputSchema } from './schemas.js';
import { approvedHttpTargetSchema } from './http-authentication.js';
import { allowedAuthentication, httpAuthenticationTypeSchema, httpsOriginSchema, slotSchema, targetRequirements } from '#lib/portable-http.js';

export const httpSetupIdSchema = z.uuid();

const proposedTarget = z.strictObject({
  target_id: z.string().regex(/^[a-z][a-z0-9_]{0,63}$/),
  description: z.string(),
  origin: httpsOriginSchema,
  ...targetRequirements,
  authentication_type: httpAuthenticationTypeSchema,
  action: z.enum(['configure', 'replace'])
}).refine((target) => allowedAuthentication(target).includes(target.authentication_type));

export const httpSetupReviewSchema = z.discriminatedUnion('status', [
  z.strictObject({
    status: z.literal('waiting_for_user'),
    connector_id: z.uuid(),
    connector_name: z.string(),
    active_revision_id: z.uuid(),
    http_targets: z.array(proposedTarget).max(16).refine((targets) => new Set(targets.map((target) => target.target_id)).size === targets.length),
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

export const httpSetupApprovalSchema = portableConfigurationInputSchema.extend({
  http_targets: z.record(proposedTarget.shape.target_id, approvedHttpTargetSchema).refine((targets) => Object.keys(targets).length <= 16)
});

export const approvalLocationSchema = z.union([
  z.tuple([z.literal('body'), z.literal('configuration')]),
  z.tuple([z.literal('body'), z.literal('http_targets'), proposedTarget.shape.target_id, z.enum(['origin', 'authentication_type', 'bearer_token', 'header_tokens', 'token_endpoint', 'client_id', 'client_secret', 'scopes'])]),
  z.tuple([z.literal('body'), z.literal('http_targets'), proposedTarget.shape.target_id, z.literal('header_tokens'), slotSchema])
]);

export type HttpSetupReview = z.infer<typeof httpSetupReviewSchema>;
export type HttpSetupApproval = z.infer<typeof httpSetupApprovalSchema>;
export type HttpSetupApprovalField = z.infer<typeof approvalLocationSchema>;
export type ProposedTarget = z.infer<typeof proposedTarget>;
