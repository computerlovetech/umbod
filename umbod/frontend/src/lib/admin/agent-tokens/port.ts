import type {
  AgentTokenMetadata, CreateAgentTokenInput,
  IssuedAgentToken, RotateAgentTokenInput, UpdateAgentInput
} from './domain/schemas';

export interface AgentTokens {
  list(): Promise<AgentTokenMetadata[]>;
  create(input: CreateAgentTokenInput): Promise<IssuedAgentToken>;
  update(agentId: string, input: UpdateAgentInput): Promise<AgentTokenMetadata>;
  rotate(agentId: string, input: RotateAgentTokenInput): Promise<IssuedAgentToken>;
  revoke(agentId: string): Promise<void>;
  deleteRevoked(agentId: string, credentialId: string): Promise<void>;
}
