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

const configuration = z.strictObject({
  ...metadata,
  endpoint_url: downstreamMcpConnectorConfigurationSchema.shape.endpoint_url,
  authentication,
  credential_action: credentialAction
}).refine(({ authentication: auth, credential_action }): boolean => {
  if (credential_action === 'remove') return auth.auth_type === 'none';
  if (credential_action === 'preserve') return true;
  return auth.auth_type === 'static_bearer' && (auth.header_type !== 'custom' || !!auth.custom_header_name);
});

export const mcpApprovalSchema = configuration.safeExtend({ bearer_token: z.string() })
  .refine(({ bearer_token, credential_action }) => credential_action === 'replace' ? !!bearer_token.trim() : bearer_token === '');

export const registeredSchema = z.strictObject({
  status: z.literal('registered'),
  connector_id: z.string().min(1),
  authorization_mode: authorizationMode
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
  configuration.safeExtend({ ...pending, operation: z.literal('configure'), connector_id: z.string().min(1) }),
  registeredSchema,
  z.strictObject({ status: z.literal('needs_attention'), reason: z.enum(['expired', 'cancelled', 'deleted', 'configuration_changed']) })
]);

export type McpSetupReview = z.infer<typeof mcpSetupReviewSchema>;
export type McpProposal = Extract<McpSetupReview, { status: 'waiting_for_user' }>;
export type McpConfiguration = Extract<McpProposal, { operation: 'configure' }>;
export type McpApproval = z.infer<typeof mcpApprovalSchema>;
export type McpRegistered = z.infer<typeof registeredSchema>;

export interface McpSetup {
  get(id: string, signal: AbortSignal): Promise<McpSetupReview>;
  cancel(id: string, signal: AbortSignal): Promise<McpSetupReview>;
  approve(id: string, body: McpApproval, signal: AbortSignal): Promise<McpRegistered>;
}
