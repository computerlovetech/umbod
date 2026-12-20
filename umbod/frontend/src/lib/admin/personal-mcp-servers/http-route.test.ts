import { describe, expect, test, vi } from 'vitest';
import { fetchUrl, parseJsonText } from '../infrastructure/fetch.test-support';
import { AdminApi } from '../infrastructure/admin-api';
import { browserTransport, SchemaValidationError } from '../infrastructure/transport';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration';
import type { PersonalServerAdministration } from './administration';
import { createFixture, policyFixture, serverFixture, inventorySummaryFixture } from './fixtures.test-support';
import type { PersonalSettings } from './domain/schemas';

function harness(response: (path: string, init: RequestInit) => unknown): { api: AdminApi; request: ReturnType<typeof vi.fn<typeof fetch>> } {
  const request = vi.fn<typeof fetch>(async (input, init) => {
    const body = response(fetchUrl(input), init ?? {});
    return body === undefined ? new Response(null, { status: 204 }) : Response.json(body, { status: init?.method === 'POST' ? 201 : 200 });
  });
  return { api: new AdminApi(browserTransport({ fetch: request, configuration: new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' }) })), request };
}

describe('personal server HTTP port contract', () => {
  test('reads and patches a connector-scoped policy, normalizing absent approval dates', async (): Promise<void> => {
    const policy = { connector_id: 'a/b', revision: 'unconfigured', tools: [], candidates: [], approved_at: null };
    const { api, request } = harness(() => policy);
    expect((await api.personalTools.get('a/b')).approved_at).toBeUndefined();
    const operation = { capability_key: 'Draft', fingerprint: 'a'.repeat(64), activation_status: 'enabled' } as const;
    const changes = { expected_revision: policy.revision, operations: [operation] };
    await api.personalTools.update('a/b', changes);
    expect(request.mock.calls.map(([url, init]) => [fetchUrl(url), init?.method])).toEqual([
      ['/api/admin/connectors/mcp/a%2Fb/personal-tools', 'GET'],
      ['/api/admin/connectors/mcp/a%2Fb/personal-tools', 'PUT']
    ]);
    expect(request.mock.calls[1][1]?.body).toBe(JSON.stringify(changes));
    await expect(api.personalTools.update('a/b', { ...changes, operations: [operation, operation] })).rejects.toMatchObject({ direction: 'outbound' });
    expect(request).toHaveBeenCalledTimes(2);
    await expect(api.personalTools.get('other')).rejects.toMatchObject({ direction: 'inbound' });
  });

  test('composes selected personal definition and policy with API base once', async () => {
    const { api, request } = harness((path) => path.endsWith('/personal-oauth') ? policyFixture() : serverFixture());
    const port: PersonalServerAdministration = api.personalServers;
    expect(await port.get('personal')).toEqual(serverFixture());
    expect(await port.policy('personal')).toEqual(policyFixture());
    expect(request.mock.calls.every(([path]) => fetchUrl(path).startsWith('/api/admin/'))).toBe(true);
    expect(request.mock.calls.some(([path]) => fetchUrl(path).includes('/api/api'))).toBe(false);
  });
  test.each<PersonalSettings['client']>([
    { kind: 'dynamic_public' },
    { kind: 'preconfigured_public', issuer_url: 'https://Issuer.test:443/Exact/', client_id: 'public' },
    { kind: 'preconfigured_confidential', issuer_url: 'https://issuer.test', client_id: 'id', token_endpoint_auth_method: 'client_secret_basic', client_secret: 'fresh-secret' },
    { kind: 'preconfigured_confidential', issuer_url: 'https://issuer.test', client_id: 'id', token_endpoint_auth_method: 'client_secret_post', client_secret: 'fresh-secret' }
  ])('creates only through dedicated personal route with exact $kind settings', async (client) => {
    const { api, request } = harness(() => serverFixture());
    const input = createFixture();
    input.configuration.oauth_configuration = { requested_scopes: ['z', 'A'], client };
    await api.personalServers.create(input);
    expect(request).toHaveBeenCalledTimes(1);
    const [path, init] = request.mock.calls[0];
    expect(path).toBe('/api/admin/connectors/mcp/personal-oauth');
    expect(init?.method).toBe('POST');
    expect(parseJsonText(init?.body)).toEqual({ ...input, configuration: { ...input.configuration, oauth_configuration: { requested_scopes: ['A', 'z'], client } } });
  });
  test('sends a complete revision-checked policy replacement with an encoded identifier', async () => {
    const { api, request } = harness((path) => path.endsWith('/personal-oauth') ? { ...policyFixture('a b'), revision: 'r2' } : { ...serverFixture(), connector_id: 'a b' });
    await api.personalServers.replacePolicy('a b', { expected_revision: 'r1', settings: { requested_scopes: ['read'], client: { kind: 'dynamic_public' } } });
    const writes = request.mock.calls.filter(([, init]) => init?.method !== 'GET');
    expect(writes.map(([path, init]) => [init?.method, path])).toEqual([['PUT', '/api/admin/connectors/mcp/a%20b/personal-oauth']]);
    expect(parseJsonText(writes[0][1]?.body)).toEqual({ expected_revision: 'r1', settings: { requested_scopes: ['read'], client: { kind: 'dynamic_public' } } });
  });
  test.each(['https://user:secret@provider.test/mcp', 'https://@provider.test/mcp', 'https://provider.test/mcp#fragment', 'https://provider.test:0/mcp'])('invalid endpoint %s fails before network', async (endpoint) => {
    const { api, request } = harness(() => serverFixture());
    const input = createFixture();
    input.configuration.endpoint_url = endpoint;
    await expect(api.personalServers.create(input)).rejects.toMatchObject({ direction: 'outbound' });
    expect(request).not.toHaveBeenCalled();
  });
  test('invalid create bodies and confidential omission fail before network', async () => {
    const { api, request } = harness(() => serverFixture());
    const input = createFixture();
    input.configuration.oauth_configuration.requested_scopes = ['read', 'read'];
    await expect(api.personalServers.create(input)).rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.personalServers.replacePolicy('personal', { expected_revision: 'r1', settings: { requested_scopes: [], client: { kind: 'preconfigured_confidential', issuer_url: 'https://issuer.test', client_id: 'id', token_endpoint_auth_method: 'client_secret_basic' } } } as never)).rejects.toThrow();
    expect(request).not.toHaveBeenCalled();
  });
  test.each(['policy', 'replacePolicy'] as const)('guards personal ownership before %s', async (operation) => {
    const { api, request } = harness(() => ({ ...serverFixture(), authorization_mode: 'shared' }));
    const result = operation === 'replacePolicy' ? api.personalServers.replacePolicy('personal', { expected_revision: 'r1', settings: { requested_scopes: [], client: { kind: 'dynamic_public' } } }) : api.personalServers[operation]('personal');
    await expect(result).rejects.toBeInstanceOf(SchemaValidationError);
    expect(request).toHaveBeenCalledTimes(1);
    expect(request.mock.calls[0][1]?.method).toBe('GET');
  });
  test('rejects response plaintext, masking placeholders and malformed ownership', async () => {
    const { api } = harness((path) => path.endsWith('/personal-oauth') ? { ...policyFixture(), client: { kind: 'preconfigured_confidential', issuer_url: 'https://issuer.test', client_id: 'id', token_endpoint_auth_method: 'client_secret_basic', client_secret_configured: true, client_secret: '********' } } : serverFixture());
    await expect(api.personalServers.policy('personal')).rejects.toMatchObject({ direction: 'inbound' });
    const { id, display_name, icon_url, auth_mode, publication_status, health } = inventorySummaryFixture();
    const missingOwnership = { id, display_name, icon_url, auth_mode, publication_status, health };
    const malformed = harness(() => ({ items: [{ kind: 'downstream_mcp', status: 'available', connectors: [missingOwnership] }] }));
    await expect(malformed.api.inventory.listKind('downstream_mcp')).rejects.toMatchObject({ direction: 'inbound' });
  });
  test('generic inventory and get include both modes and shared commands explicitly guard personal ownership', async () => {
    const { api, request } = harness((path) => path.endsWith('?kind=downstream_mcp') ? { items: [{ kind: 'downstream_mcp', status: 'available', connectors: [inventorySummaryFixture(), { ...inventorySummaryFixture('shared'), authorization_mode: 'shared', auth_mode: 'none' }] }] } : serverFixture());
    expect((await api.inventory.listKind('downstream_mcp')).connectors.map((row) => row.authorization_mode)).toEqual(['personal', 'shared']);
    expect(await api.inventory.get('downstream_mcp', 'personal')).toEqual(serverFixture());
    request.mockClear();
    const shared = api.downstreamMcpConnectors;
    const operations = [() => shared.discover('personal'), () => shared.requireShared('personal'), () => api.configuration.downstream_mcp.replace('personal', { configuration: { endpoint_url: 'https://p.test', auth_mode: 'none', bearer_token: null } }), () => shared.patchMetadata('personal', { display_name: 'Name' })];
    for (const operation of operations) await expect(operation()).rejects.toMatchObject({ direction: 'inbound' });
    expect(request).toHaveBeenCalledTimes(operations.length);
    expect(request.mock.calls.every(([, init]) => init?.method === 'GET')).toBe(true);
    expect(request.mock.calls.every(([path]) => fetchUrl(path).endsWith('/inventory/downstream_mcp/personal'))).toBe(true);
  });
  test.each([{}, { metadata: { display_name: 'Accounting' } }])('replaces shared MCP configuration with %j in one write without returning the credential', async (changes): Promise<void> => {
    const id = 'org/server';
    const settings = { endpoint_url: 'https://example.test/mcp', auth_mode: 'static_bearer', header_type: 'bearer', custom_header_name: null } as const;
    const saved = { ...settings, authorization_mode: 'shared', credential_configured: true };
    const { api, request } = harness((_, init) => init.method === 'GET'
      ? { ...serverFixture('shared'), connector_id: id, authorization_mode: 'shared', auth_mode: 'static_bearer' }
      : {
        resource: { kind: 'downstream_mcp', id }, display_name: 'Example', description: 'MCP',
        configured: true, available_actions: ['save'], configured_secrets: ['bearer_token'],
        values: { endpoint_url: settings.endpoint_url, auth_mode: settings.auth_mode, header_type: 'bearer' },
        schema: {
          type: 'object', required: ['endpoint_url', 'auth_mode'], additionalProperties: false,
          properties: {
            endpoint_url: { type: 'string', title: 'Endpoint', format: 'uri', writeOnly: false },
            auth_mode: { type: 'string', title: 'Authentication', writeOnly: false, enum: ['none', 'static_bearer'] },
            header_type: { type: 'string', title: 'Header', writeOnly: false },
            bearer_token: { type: 'string', title: 'Token', writeOnly: true }
          }
        }
      });
    const input = { ...settings, bearer_token: null };
    await expect(api.configuration.downstream_mcp.replace(id, { configuration: input, ...changes })).resolves.toEqual(saved);
    expect(request.mock.calls.map(([url, init]) => [init?.method, fetchUrl(url)])).toEqual([
      ['GET', '/api/admin/connectors/inventory/downstream_mcp/org%2Fserver'],
      ['PUT', '/api/admin/connectors/downstream_mcp/org%2Fserver/configuration']
    ]);
    expect(parseJsonText(request.mock.calls[1][1]?.body)).toEqual({
      ...changes,
      configuration: { endpoint_url: settings.endpoint_url, auth_mode: settings.auth_mode, header_type: 'bearer' }
    });
  });
  test.each(['shared', 'personal'] as const)('generic publication, withdrawal and deletion support %s through common endpoints', async (mode) => {
    const { api, request } = harness((path, init) => {
      if (init.method === 'POST') return { connector_id: mode, publication_status: path.endsWith('/publish') ? 'published' : 'unpublished' };
      if (init.method === 'DELETE') return undefined;
      return { ...serverFixture(mode), authorization_mode: mode, auth_mode: mode === 'personal' ? 'oauth' : 'none' };
    });
    await api.publication.change('downstream_mcp', mode, 'publish');
    await api.publication.change('downstream_mcp', mode, 'unpublish');
    await api.downstreamMcpConnectors.delete(mode);
    const writes = request.mock.calls.filter(([, init]) => init?.method !== 'GET');
    expect(writes.map(([path, init]) => [init?.method, path])).toEqual([['POST', `/api/admin/connectors/downstream_mcp/${mode}/publish`], ['POST', `/api/admin/connectors/downstream_mcp/${mode}/unpublish`], ['DELETE', `/api/admin/connectors/mcp/${mode}`]]);
    expect(writes.every(([, init]) => init?.body === undefined)).toBe(true);
  });
});
