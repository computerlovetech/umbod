import { SchemaValidationError, type Transport } from '../infrastructure/transport.js';
import {
  createGitHubAppConnectionSchema, githubAppConnectionIdSchema, githubAppConnectionKeySchema,
  githubAppConnectionListSchema, githubAppConnectionSchema,
  type CreateGitHubAppConnection, type GitHubAppConnection, type GitHubAppConnectionKey
} from './domain/github-app-connection-schemas.js';
import type { GitHubAppConnections } from './github-app-connections-port.js';

const path = '/admin/skill-source-github-app-connections';

export class GitHubAppConnectionsRoute implements GitHubAppConnections {
  constructor(private readonly transport: Transport) {}

  async list(signal: AbortSignal): Promise<readonly GitHubAppConnection[]> {
    const { items } = await this.transport.request({
      method: 'GET', path, outputSchema: githubAppConnectionListSchema, expectedStatus: 200, signal
    });
    return items;
  }

  create(connection: CreateGitHubAppConnection, signal: AbortSignal): Promise<GitHubAppConnection> {
    return this.transport.request({
      method: 'POST', path, expectedStatus: 201, redirect: 'error', signal,
      requestBody: { kind: 'json', schema: createGitHubAppConnectionSchema, value: connection },
      outputSchema: githubAppConnectionSchema
    });
  }

  async rotateKey(id: string, key: GitHubAppConnectionKey, signal: AbortSignal): Promise<void> {
    const parsed = githubAppConnectionIdSchema.safeParse(id);
    if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
    await this.transport.request<void>({
      method: 'PUT', path: `${path}/${parsed.data}/key`, expectedStatus: 204, redirect: 'error', signal,
      requestBody: { kind: 'json', schema: githubAppConnectionKeySchema, value: key }
    });
  }
}
