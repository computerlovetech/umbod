import { z } from 'zod';
import {
  downstreamMcpCapabilityDescriptionSchema, downstreamMcpConnectorConfigurationSchema, downstreamMcpCustomHeaderNameSchema, downstreamMcpHeaderTypeSchema,
  downstreamMcpPublicPathSchema, downstreamMcpToolNamePrefixSchema
} from './downstream-mcp-connectors.js';
import { discoveryEndpointSchema } from './personal-mcp-servers/domain/discovery.js';

export const mcpSetupIdSchema = z.uuid();
const authorizationMode = z.enum(['personal', 'shared']);
const authentication = z.discriminatedUnion('auth_type', [
  z.strictObject({ auth_type: z.literal('none'), authorization_mode: z.literal('shared') }),
  z.strictObject({ auth_type: z.literal('oauth'), authorization_mode: authorizationMode }),
  z.strictObject({
    auth_type: z.literal('static_bearer'), authorization_mode: z.literal('shared'),
    header_type: downstreamMcpHeaderTypeSchema, custom_header_name: downstreamMcpCustomHeaderNameSchema.or(z.literal(''))
  }).refine((auth) => auth.header_type === 'custom' || !auth.custom_header_name)
]);
const credentialAction = z.enum(['preserve', 'replace', 'remove']);
const metadata = {
  display_name: z.string().trim().min(1),
  capability_description: downstreamMcpCapabilityDescriptionSchema,
  tool_name_prefix: downstreamMcpToolNamePrefixSchema,
  public_path: downstreamMcpPublicPathSchema
};
const pending = {
  status: z.literal('waiting_for_user'),
  setup_id: mcpSetupIdSchema,
  credential_configured: z.boolean(),
  credential_action: credentialAction,
  expires_at: z.iso.datetime({ offset: true })
};

const sharedAuthentication = authentication.refine((auth) =>
  auth.authorization_mode === 'shared' && (auth.auth_type !== 'static_bearer' || auth.header_type !== 'custom' || (!!auth.custom_header_name && auth.custom_header_name.length <= 128))
);
const endpoint = downstreamMcpConnectorConfigurationSchema.shape.endpoint_url;
const reviewedSettings = z.strictObject({
  review_version: z.int().nonnegative(),
  endpoint_url: endpoint,
  authentication: sharedAuthentication,
  credential_action: credentialAction
}).refine(({ authentication: auth, credential_action }): boolean => {
  if (credential_action === 'remove') return auth.auth_type === 'none';
  if (credential_action === 'preserve') return true;
  return auth.auth_type === 'static_bearer';
});

const credentialPath = /\/(?:sk[-_]|pk_live_|gh[pousr]_|github_pat_|xox[baprs]-|eyJ[a-z0-9_-]+\.[a-z0-9_-]+\.|(?:access[-_]?token|api[-_]?key|bearer|secret|token)\/|[a-z0-9_-]{48,}(?:\/|$))/i;
const publicEndpoint = discoveryEndpointSchema.refine((value): boolean => /^https:\/\/[a-z0-9.-]+(?:\/|$)/i.test(value));

export function mcpCorrectionSchema(currentEndpoint: string): typeof reviewedSettings {
  return reviewedSettings.safeExtend({
    endpoint_url: endpoint.refine((value): boolean => {
      const match = /^https?:\/\/[^/?#@]+(\/[a-z0-9._~/-]*)?$/i.exec(value);
      const path = match?.[1] ?? '/';
      return !!match && value.length <= 2048 && !path.includes('//') && !/\/\.{1,2}(?:\/|$)/.test(path)
        && !credentialPath.test(path) && (value === currentEndpoint || publicEndpoint.safeParse(value).success);
    })
  });
}

export const mcpApprovalSchema = reviewedSettings.safeExtend({ ...metadata, bearer_token: z.string().regex(/^[^\r\n]*$/) })
  .refine(({ bearer_token, credential_action }) => credential_action === 'replace' ? !!bearer_token.trim() && bearer_token.trim() !== '**********' : bearer_token === '');

export const registeredSchema = z.strictObject({
  status: z.literal('registered'),
  connector_id: z.string().min(1),
  authorization_mode: authorizationMode
});

export const mcpConfigurationSchema = reviewedSettings.safeExtend({
  ...pending, ...metadata, operation: z.literal('configure'), connector_id: z.string().min(1),
  current_authentication: sharedAuthentication, current_endpoint_url: endpoint
}).refine(({ authentication, current_authentication: current, credential_action, endpoint_url, current_endpoint_url }) => {
  if (credential_action === 'remove') return current.auth_type === 'static_bearer';
  if (credential_action === 'replace') return current.auth_type !== 'oauth';
  return JSON.stringify(authentication) === JSON.stringify(current)
    && (current.auth_type === 'none' || endpoint_url === current_endpoint_url);
});

export const mcpSetupReviewSchema = z.union([
  z.strictObject({
    ...pending, operation: z.literal('create'), connector_id: z.literal(''),
    endpoint_url: discoveryEndpointSchema.or(z.literal('')),
    authentication: authentication.or(z.strictObject({ auth_type: z.literal('unspecified') })),
    display_name: metadata.display_name.or(z.literal('')),
    capability_description: metadata.capability_description.or(z.literal('')),
    tool_name_prefix: metadata.tool_name_prefix.or(z.literal('')),
    public_path: metadata.public_path.or(z.literal(''))
  }),
  mcpConfigurationSchema,
  registeredSchema,
  z.strictObject({ status: z.literal('needs_attention'), reason: z.enum(['expired', 'cancelled', 'deleted', 'configuration_changed']) })
]);

export type McpSetupReview = z.infer<typeof mcpSetupReviewSchema>;
export type McpProposal = Extract<McpSetupReview, { status: 'waiting_for_user' }>;
export type McpConfiguration = Extract<McpProposal, { operation: 'configure' }>;
export type McpCorrection = z.infer<typeof reviewedSettings>;
export type McpApproval = z.infer<typeof mcpApprovalSchema>;
export type McpRegistered = z.infer<typeof registeredSchema>;

export interface McpSetup {
  get(id: string, signal: AbortSignal): Promise<McpSetupReview>;
  cancel(id: string, signal: AbortSignal): Promise<McpSetupReview>;
  reprepare(id: string, body: McpCorrection, currentEndpoint: string, signal: AbortSignal): Promise<McpConfiguration>;
  approve(id: string, body: McpApproval, signal: AbortSignal): Promise<McpRegistered>;
}
