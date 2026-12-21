import { z } from 'zod';
import { mcpSetupReviewSchema } from '#lib/admin/mcp-setup.js';
import { dynamicClientSchema, dynamicConfidentialClientSchema, issuerSchema, policySchema, scopesSchema, settingsSchema, type PersonalServerCreate } from '#lib/admin/personal-mcp-servers/domain/schemas.js';
import { discoveryEndpointSchema, endpointDiscoveryResultSchema } from '#lib/admin/personal-mcp-servers/domain/discovery.js';
import type { PersonalSaveResult } from '#lib/admin/personal-mcp-servers/domain/setup.js';
import type { PersonalServerDiscovery } from '#lib/admin/personal-mcp-servers/discovery-administration.js';

export const referenceSchema = z.strictObject({
  setupId: z.uuidv4().lowercase(),
  mechanism: z.enum(['browser_review', 'embedded_review'])
});

const method = dynamicConfidentialClientSchema.shape.token_endpoint_auth_method;
const client = z.discriminatedUnion('kind', [
  dynamicClientSchema,
  dynamicConfidentialClientSchema.partial({ token_endpoint_auth_method: true }),
  z.strictObject({ kind: z.literal('preconfigured_public'), issuer_url: issuerSchema.optional() }),
  z.strictObject({
    kind: z.literal('preconfigured_confidential'), issuer_url: issuerSchema.optional(),
    token_endpoint_auth_method: method.optional()
  })
]);
const metadata = z.discriminatedUnion('kind', [
  z.strictObject({
    kind: z.literal('manual_required'),
    reason: z.enum(['missing_endpoint', 'unsupported', 'unavailable', 'invalid_response'])
  }),
  endpointDiscoveryResultSchema.options[0],
  endpointDiscoveryResultSchema.options[1].extend({
    automatic_client: z.discriminatedUnion('kind', [
      dynamicClientSchema.omit({ approved_issuers: true }),
      dynamicConfidentialClientSchema.omit({ approved_issuers: true }),
      z.strictObject({ kind: z.literal('unavailable') })
    ]),
    token_endpoint_auth_methods: z.array(method.or(z.literal('none'))).max(16)
  })
]);
const binding = { setup_id: referenceSchema.shape.setupId, mechanism: referenceSchema.shape.mechanism };
const prefill = z.strictObject({ requested_scopes: scopesSchema.optional(), client: client.optional() });
const expires_at = z.iso.datetime({ offset: true }).regex(/(?:Z|\+00:00)$/);
const guards = {
  review_version: z.literal(0),
  expected_revision: z.string().regex(/^[0-9a-f]{64}$/),
  expected_policy_revision: policySchema.shape.revision
};
export const approvalSchema = z.strictObject({ ...guards, settings: settingsSchema, confirm_replacement: z.literal(true) });
const replacement = z.strictObject({
  ...binding, ...guards, expires_at,
  status: z.literal('waiting_for_user'), operation: z.literal('configure'),
  connector_id: policySchema.shape.connector_id, display_name: z.string().trim().min(1),
  endpoint_url: discoveryEndpointSchema, policy: policySchema,
  personal_oauth: z.strictObject({
    prefill, impact: z.literal('replacement_unpublishes_and_requires_reauthorization'),
    metadata: z.strictObject({ kind: z.literal('manual_required'), reason: z.literal('not_requested') })
  })
}).refine(({ connector_id, expected_policy_revision, policy }) =>
  policy.connector_id === connector_id && policy.revision === expected_policy_revision
);
const creation = mcpSetupReviewSchema.options[0].extend({
  ...binding, expires_at,
  credential_action: z.literal('preserve'),
  credential_configured: z.literal(false),
  authentication: z.strictObject({ auth_type: z.literal('oauth'), authorization_mode: z.literal('personal') }),
  personal_oauth: z.strictObject({
    prefill,
    metadata,
    impact: z.literal('new_connector')
  })
});
const review = z.union([
  creation, replacement,
  mcpSetupReviewSchema.options[2].extend({ ...binding, authorization_mode: z.literal('personal') }),
  mcpSetupReviewSchema.options[3].extend(binding)
]);

export type Reference = z.infer<typeof referenceSchema>;
export type Review = z.infer<typeof review>;
export type Pending = Extract<Review, { status: 'waiting_for_user' }>;
export type SaveInput = PersonalServerCreate | z.infer<typeof approvalSchema>;

export function boundReview(reference: Reference): typeof review {
  return review.refine((value): boolean => value.setup_id === reference.setupId && value.mechanism === reference.mechanism);
}

export type Save = PersonalSaveResult | { outcome: 'rejected'; message: string };

export type DecisionMarker = { target: string; value: string };

export interface DecisionMarkers {
  pending(setupId: string): DecisionMarker | undefined;
  begin(setupId: string, expiresAt: string, target: string, signal: AbortSignal): Promise<DecisionMarker | undefined>;
  clear(setupId: string, marker: DecisionMarker): Promise<boolean>;
}

export interface PersonalReviews {
  discovery: PersonalServerDiscovery;
  inspect(reference: Reference, signal: AbortSignal): Promise<Review>;
  cancel(reference: Reference, signal: AbortSignal): Promise<Review>;
  save(reference: Reference, input: SaveInput, signal: AbortSignal): Promise<Save>;
}
