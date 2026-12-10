import { expect, it, vi } from 'vitest';
import { AdminApi } from '../infrastructure/admin-api.js';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration.js';
import { browserTransport, type Transport, type TransportRequest } from '../infrastructure/transport.js';
import type { CreateGitHubAppConnection } from './domain/github-app-connection-schemas.js';
import type { GitHubAppConnections } from './github-app-connections-port.js';
import { storedGitHubAppConnection } from './github-app-connections.test-support.js';

const path = '/admin/skill-source-github-app-connections';
const { id, ...metadata } = storedGitHubAppConnection;
const key = { private_key: 'test PEM' };
const command: CreateGitHubAppConnection = { ...metadata, ...key };

class RecordingTransport implements Transport {
  readonly requests: TransportRequest<unknown>[] = [];

  constructor(private readonly responses: readonly unknown[]) {}

  request<T>(request: TransportRequest<T>): Promise<T> {
    const response = this.responses[this.requests.length];
    this.requests.push(request);
    if (request.outputSchema) return request.outputSchema.parseAsync(response);
    if (request.expectedStatus === 204) return Promise.resolve(undefined as T);
    return Promise.reject(new Error('Expected a response contract'));
  }
}

function client(response: Response): { api: GitHubAppConnections; fetch: ReturnType<typeof vi.fn<typeof globalThis.fetch>> } {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(response);
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  return { api: new AdminApi(browserTransport({ fetch, configuration })).gitHubAppConnections, fetch };
}

it('lists safe connection metadata, creates a connection and replaces only its key through the admin transport', async (): Promise<void> => {
  const transport = new RecordingTransport([{ items: [storedGitHubAppConnection] }, storedGitHubAppConnection, undefined]);
  const api = new AdminApi(transport).gitHubAppConnections;
  const { signal } = new AbortController();
  await expect(api.list(signal)).resolves.toEqual([storedGitHubAppConnection]);
  await expect(api.create(command, signal)).resolves.toEqual(storedGitHubAppConnection);
  await expect(api.rotateKey(id, key, signal)).resolves.toBeUndefined();
  expect(transport.requests.map((request) => [
    request.method, request.path, request.expectedStatus, request.signal,
    request.requestBody?.kind === 'json' ? request.requestBody.schema.parse(request.requestBody.value) : undefined
  ])).toEqual([
    ['GET', path, 200, signal, undefined], ['POST', path, 201, signal, command],
    ['PUT', `${path}/${id}/key`, 204, signal, key]
  ]);
});

it('rejects unsafe IDs and blocks redirects for mutations carrying a key', async (): Promise<void> => {
  const { api, fetch } = client(Response.json(storedGitHubAppConnection, { status: 201 }));
  const { signal } = new AbortController();
  await expect(api.create({ ...command, repository_id: Number.MAX_SAFE_INTEGER + 1 }, signal)).rejects.toMatchObject({ direction: 'outbound' });
  await expect(api.create({ ...command, app_id: 0 }, signal)).rejects.toMatchObject({ direction: 'outbound' });
  await expect(api.rotateKey('..', key, signal)).rejects.toMatchObject({ direction: 'outbound' });
  expect(fetch).not.toHaveBeenCalled();
  await expect(api.create(command, signal)).resolves.toEqual(storedGitHubAppConnection);
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`/api${path}`, expect.objectContaining({ method: 'POST', redirect: 'error' }));
});

it('does not expose a key unexpectedly included in an inventory response', async (): Promise<void> => {
  const { api } = client(Response.json({ items: [{ ...storedGitHubAppConnection, ...key }] }));
  await expect(api.list(new AbortController().signal)).rejects.toMatchObject({ direction: 'inbound' });
});
