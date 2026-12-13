import { z } from 'zod';
import { downstreamMcpCapabilityDescriptionSchema, downstreamMcpPublicPathSchema, downstreamMcpToolNamePrefixSchema } from './downstream-mcp-connectors.js';
import { discoveryEndpointSchema } from './personal-mcp-servers/domain/discovery.js';

export const mcpSetupIdSchema = z.uuid();
export const mcpSetupReviewSchema = z.discriminatedUnion('status', [
  z.strictObject({
    status: z.literal('waiting_for_user'),
    setup_id: mcpSetupIdSchema,
    endpoint_url: discoveryEndpointSchema,
    display_name: z.string().trim().min(1),
    capability_description: downstreamMcpCapabilityDescriptionSchema,
    tool_name_prefix: downstreamMcpToolNamePrefixSchema,
    public_path: downstreamMcpPublicPathSchema,
    expires_at: z.iso.datetime({ offset: true })
  }),
  z.strictObject({
    status: z.literal('registered'),
    connector_id: z.string().min(1),
    authorization_mode: z.enum(['personal', 'shared'])
  }),
  z.strictObject({ status: z.literal('needs_attention'), reason: z.enum(['expired', 'cancelled', 'deleted']) })
]);

export type McpSetupReview = z.infer<typeof mcpSetupReviewSchema>;
export type McpProposal = Extract<McpSetupReview, { status: 'waiting_for_user' }>;

export interface McpSetup {
  get(id: string, signal: AbortSignal): Promise<McpSetupReview>;
  cancel(id: string, signal: AbortSignal): Promise<McpSetupReview>;
}
