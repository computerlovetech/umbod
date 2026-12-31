import { agentIdSegment } from '../agent-id-segment';
import type { Transport } from '../infrastructure/transport';
import {
  agentTokenMetadataSchema,
  updateAgentSchema,
  type UpdateAgentInput,
  agentTokenListSchema,
  createAgentTokenSchema,
  issuedAgentTokenSchema,
  rotateAgentTokenSchema,
  type AgentTokenMetadata,
  type CreateAgentTokenInput,
  type IssuedAgentToken,
  type RotateAgentTokenInput
} from './domain/schemas';
import type { AgentTokens } from './port';

const path = '/admin/tokens/agents';

function agentPath(agentId: string): string {
  return `${path}/${agentIdSegment(agentId)}`;
}

export class AgentTokensRoute implements AgentTokens {
  constructor(private readonly transport: Transport) {}

  list(): Promise<AgentTokenMetadata[]> {
    return this.transport.request({ method: 'GET', path, outputSchema: agentTokenListSchema });
  }

  async update(agentId: string, input: UpdateAgentInput): Promise<AgentTokenMetadata> {
    return this.transport.request({
      method: 'PUT',
      path: agentPath(agentId),
      requestBody: { kind: 'json', value: input, schema: updateAgentSchema },
      outputSchema: agentTokenMetadataSchema.refine((agent) => agent.agent_id === agentId)
    });
  }

  create(input: CreateAgentTokenInput): Promise<IssuedAgentToken> {
    return this.transport.request({
      method: 'POST',
      path,
      requestBody: { kind: 'json', value: input, schema: createAgentTokenSchema },
      outputSchema: issuedAgentTokenSchema
    });
  }

  async rotate(agentId: string, input: RotateAgentTokenInput): Promise<IssuedAgentToken> {
    return this.transport.request({
      method: 'POST',
      path: `${agentPath(agentId)}/rotate`,
      requestBody: { kind: 'json', value: input, schema: rotateAgentTokenSchema },
      outputSchema: issuedAgentTokenSchema.refine((issued) => issued.metadata.agent_id === agentId)
    });
  }

  async revoke(agentId: string): Promise<void> {
    return this.transport.request({ method: 'DELETE', path: agentPath(agentId), expectedStatus: 204, redirect: 'error' });
  }

  async deleteRevoked(agentId: string, credentialId: string): Promise<void> {
    return this.transport.request({
      method: 'DELETE',
      path: `${agentPath(agentId)}/credentials/${agentIdSegment(credentialId)}`,
      expectedStatus: 204,
      redirect: 'error'
    });
  }
}
