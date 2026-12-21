import { connectorProposalPath, type ProposalAction } from './infrastructure/connector-proposal-path.js';
import { SchemaValidationError, type Transport } from './infrastructure/http-transport.js';
import { mcpConfigurationSchema, mcpCorrectionSchema, type McpConfiguration, type McpCorrection, mcpApprovalSchema, registeredSchema, type McpApproval, type McpRegistered, mcpSetupIdSchema, mcpSetupReviewSchema, type McpSetup, type McpSetupReview } from './mcp-setup.js';

function setupPath(id: string, action: ProposalAction = ''): string {
  const parsed = mcpSetupIdSchema.safeParse(id);
  if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
  return connectorProposalPath(parsed.data, action);
}

export class McpSetupRoute implements McpSetup {
  constructor(private readonly transport: Transport) {}

  get(id: string, signal: AbortSignal): Promise<McpSetupReview> {
    return this.transport.request({
      method: 'GET', path: setupPath(id), signal, privateSameOrigin: true,
      outputSchema: mcpSetupReviewSchema.refine((result): boolean => result.status !== 'waiting_for_user' || result.setup_id === id)
    });
  }

  reprepare(id: string, body: McpCorrection, currentEndpoint: string, signal: AbortSignal): Promise<McpConfiguration> {
    return this.transport.request({
      method: 'POST', path: setupPath(id, '/reprepare'), signal, privateSameOrigin: true,
      body, inputSchema: mcpCorrectionSchema(currentEndpoint),
      outputSchema: mcpConfigurationSchema.refine((review) => review.setup_id === id && review.review_version === body.review_version + 1)
    });
  }

  approve(id: string, body: McpApproval, signal: AbortSignal): Promise<McpRegistered> {
    return this.transport.request({
      method: 'POST', path: setupPath(id, '/approve'), signal, privateSameOrigin: true,
      body, inputSchema: mcpApprovalSchema, outputSchema: registeredSchema
    });
  }

  cancel(id: string, signal: AbortSignal): Promise<McpSetupReview> {
    return this.transport.request({
      method: 'POST', path: setupPath(id, '/cancel'), signal, privateSameOrigin: true,
      outputSchema: mcpSetupReviewSchema.refine((result): boolean => result.status !== 'waiting_for_user')
    });
  }
}

export function setupCreateOptions(setupId?: string): { conditionalHeaders?: { 'X-Umbod-Setup-Id': string }; privateSameOrigin?: true } {
  return setupId === undefined ? {} : { conditionalHeaders: { 'X-Umbod-Setup-Id': setupId }, privateSameOrigin: true };
}
