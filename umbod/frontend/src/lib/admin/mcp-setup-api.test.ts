import { expect, test, vi } from 'vitest';
import { AdminApi } from './infrastructure/admin-api.js';
import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration.js';
import { browserTransport, HttpError, SchemaValidationError } from './infrastructure/transport.js';

const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
const url = `/api/admin/connector-proposals/${id}`;
const waiting = { status: 'waiting_for_user', setup_id: id, operation: 'create', connector_id: '', authentication: { auth_type: 'unspecified' }, credential_action: 'preserve', credential_configured: false, endpoint_url: 'https://provider.test/mcp', display_name: 'Acme', capability_description: 'Search projects', tool_name_prefix: 'Project_Kit', public_path: '/mcp/proxies/work-tools', expires_at: '2030-10-10T12:00:00Z' };
const signal = new AbortController().signal;
const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: 'https://api.example.test/api', mcpBaseUrl: '/mcp' });

test('review and bodyless cancellation stay same-origin and reject unrelated proposals', async (): Promise<void> => {
  const cancelled = { status: 'needs_attention', reason: 'cancelled' };
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json(waiting))
    .mockResolvedValueOnce(Response.json(cancelled))
    .mockResolvedValueOnce(Response.json({ ...waiting, setup_id: crypto.randomUUID() }));
  const api = new AdminApi(browserTransport({ configuration, fetch })).mcpSetup;
  await expect(api.get(id, signal)).resolves.toEqual(waiting);
  await expect(api.cancel(id, signal)).resolves.toEqual(cancelled);
  const privacy = { mode: 'same-origin', cache: 'no-store', redirect: 'error', referrerPolicy: 'strict-origin', headers: { 'X-Umbod-Web-Request': '1' } };
  expect(fetch.mock.calls[0]).toMatchObject([url, { method: 'GET', ...privacy }]);
  expect(fetch.mock.calls[1]).toMatchObject([`${url}/cancel`, { method: 'POST', ...privacy }]);
  expect(fetch.mock.calls[1][1]?.body).toBeUndefined();
  await expect(api.get(id, signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

test.each([
  { capability_description: '   ' }, { tool_name_prefix: 'bad prefix' }, { public_path: 'work-tools' },
  { public_path: '/mcp/proxies/oauth' }, { auth_mode: 'static_bearer' }, { bearer_token: 'unexpected' }
])('rejects invalid or unrequested setup metadata %o', async (invalid): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({ ...waiting, ...invalid }));
  const api = new AdminApi(browserTransport({ configuration, fetch })).mcpSetup;
  await expect(api.get(id, signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

test('creation accepts an entirely empty configuration but configuration review requires an endpoint', async (): Promise<void> => {
  const draft = { ...waiting, endpoint_url: '', display_name: '', capability_description: '', tool_name_prefix: '', public_path: '' };
  const configure = { ...waiting, endpoint_url: '', operation: 'configure', connector_id: 'acme', authentication: { auth_type: 'none', authorization_mode: 'shared' } };
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json(draft))
    .mockResolvedValueOnce(Response.json(configure));
  const api = new AdminApi(browserTransport({ configuration, fetch })).mcpSetup;
  await expect(api.get(id, signal)).resolves.toEqual(draft);
  await expect(api.get(id, signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

test('create accepts empty suggestions without accepting nested credentials', async (): Promise<void> => {
  const authentication = { auth_type: 'static_bearer', authorization_mode: 'shared', header_type: 'custom', custom_header_name: '' };
  const draft = { ...waiting, display_name: '', capability_description: '', tool_name_prefix: '', public_path: '', authentication };
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json(draft))
    .mockResolvedValueOnce(Response.json({ ...draft, authentication: { ...authentication, bearer_token: 'unexpected' } }));
  const api = new AdminApi(browserTransport({ configuration, fetch })).mcpSetup;
  await expect(api.get(id, signal)).resolves.toEqual(draft);
  await expect(api.get(id, signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

test('configuration preserves the exact endpoint and requires the replacement header destination', async (): Promise<void> => {
  const authentication = { auth_type: 'static_bearer', authorization_mode: 'shared', header_type: 'custom', custom_header_name: 'X-Key' };
  const proposal = { ...waiting, review_version: 0, current_authentication: { auth_type: 'none', authorization_mode: 'shared' }, current_endpoint_url: waiting.endpoint_url, operation: 'configure', connector_id: 'acme', credential_action: 'replace', authentication };
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json(proposal))
    .mockResolvedValueOnce(Response.json({ ...proposal, authentication: { ...authentication, custom_header_name: '' } }));
  const api = new AdminApi(browserTransport({ configuration, fetch })).mcpSetup;
  await expect(api.get(id, signal)).resolves.toEqual(proposal);
  await expect(api.get(id, signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

test('approval validates replacement credentials and posts only the reviewed fields to the private route', async (): Promise<void> => {
  const registered = { status: 'registered', connector_id: 'acme', authorization_mode: 'shared' };
  const authentication = { auth_type: 'static_bearer', authorization_mode: 'shared', header_type: 'custom', custom_header_name: 'X-Api-Key' } as const;
  const { endpoint_url, display_name, capability_description, tool_name_prefix, public_path } = waiting;
  const body = { review_version: 0, endpoint_url, display_name, capability_description, tool_name_prefix, public_path, authentication, credential_action: 'replace' as const, bearer_token: 'new-token' };
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(Response.json(registered));
  const api = new AdminApi(browserTransport({ configuration, fetch })).mcpSetup;
  await expect(api.approve(id, { ...body, bearer_token: '' }, signal)).rejects.toBeInstanceOf(SchemaValidationError);
  await expect(api.approve(id, { ...body, authentication: { ...authentication, custom_header_name: '' } }, signal)).rejects.toBeInstanceOf(SchemaValidationError);
  await expect(api.approve(id, body, signal)).resolves.toEqual(registered);
  expect(fetch).toHaveBeenCalledOnce();
  expect(fetch.mock.calls[0]).toMatchObject([`${url}/approve`, { method: 'POST', mode: 'same-origin', cache: 'no-store', redirect: 'error' }]);
  const payload = fetch.mock.calls[0][1]?.body;
  if (typeof payload !== 'string') throw new Error('Expected JSON approval');
  expect(JSON.parse(payload)).toEqual(body);
});

test('reprepare sends only versioned public settings and binds the returned review to the same setup and next version', async (): Promise<void> => {
  const authentication = { auth_type: 'static_bearer', authorization_mode: 'shared', header_type: 'bearer', custom_header_name: '' } as const;
  const currentEndpoint = 'https://example.org:8443/mcp';
  const body = { endpoint_url: currentEndpoint, authentication, credential_action: 'replace' as const, review_version: 2 };
  const proposal = { ...waiting, ...body, review_version: 3, current_endpoint_url: currentEndpoint, current_authentication: authentication, operation: 'configure', connector_id: 'acme' };
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json(proposal))
    .mockResolvedValueOnce(Response.json({ ...proposal, review_version: 2 }))
    .mockResolvedValueOnce(Response.json({ ...proposal, setup_id: crypto.randomUUID() }));
  const api = new AdminApi(browserTransport({ configuration, fetch })).mcpSetup;
  for (const invalid of [{ bearer_token: '' }, { authentication: { ...authentication, bearer_token: 'private' } },
    { review_version: -1 }, { current_endpoint_url: currentEndpoint },
    { endpoint_url: 'https://example.org:9443/mcp' }, { endpoint_url: 'https://example.org:8443/other' }, { endpoint_url: 'https://user:password@provider.test/mcp' },
    { endpoint_url: 'https://provider.test/mcp?token=private' }, { endpoint_url: 'https://provider.test/token/private' }, { credential_action: 'remove' as const }]) {
    const request = { ...body, ...invalid };
    await expect(api.reprepare(id, request, currentEndpoint, signal)).rejects.toBeInstanceOf(SchemaValidationError);
  }
  for (const unsafe of ['https://user:password@example.org/mcp', 'https://example.org/token/private', 'https://example.org/mcp?token=private']) {
    await expect(api.reprepare(id, { ...body, endpoint_url: unsafe }, unsafe, signal)).rejects.toBeInstanceOf(SchemaValidationError);
  }
  expect(fetch).not.toHaveBeenCalled();
  await expect(api.reprepare(id, body, currentEndpoint, signal)).resolves.toEqual(proposal);
  expect(fetch.mock.calls[0]).toMatchObject([`${url}/reprepare`, { method: 'POST', mode: 'same-origin', cache: 'no-store', redirect: 'error' }]);
  const payload = fetch.mock.calls[0][1]?.body;
  if (typeof payload !== 'string') throw new Error('Expected JSON correction');
  expect(JSON.parse(payload)).toEqual(body);
  await expect(api.reprepare(id, body, currentEndpoint, signal)).rejects.toBeInstanceOf(SchemaValidationError);
  await expect(api.reprepare(id, body, currentEndpoint, signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

test('only the two handoff creates carry a validated setup header, never the body or a subsequent create', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>(() => Promise.resolve(Response.json({}, { status: 409 })));
  const api = new AdminApi(browserTransport({ configuration, fetch }));
  const metadata = { display_name: 'Acme MCP', tool_name_prefix: 'Acme_MCP', capability_description: 'Search projects', public_path: '/mcp/proxies/acme-mcp' };
  const endpoint_url = 'https://provider.test/mcp';
  const shared = { metadata, configuration: { endpoint_url, auth_mode: 'none' as const, header_type: null, custom_header_name: null, bearer_token: null }, capability_description_override: { state: 'system' as const } };
  const personal = { metadata, configuration: { endpoint_url, oauth_configuration: { requested_scopes: [], client: { kind: 'dynamic_public' as const } } } };
  await expect(api.downstreamMcpConnectors.create(shared, id)).rejects.toBeInstanceOf(HttpError);
  await expect(api.personalServers.create(personal, id)).rejects.toBeInstanceOf(HttpError);
  await expect(api.downstreamMcpConnectors.create(shared)).rejects.toBeInstanceOf(HttpError);
  await expect(api.personalServers.create(personal)).rejects.toBeInstanceOf(HttpError);
  await expect(api.personalServers.create(personal, 'invalid')).rejects.toBeInstanceOf(SchemaValidationError);
  expect(fetch.mock.calls.map(([, init]) => new Headers(init?.headers).get('X-Umbod-Setup-Id'))).toEqual([id, id, null, null]);
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/admin/connectors/mcp', '/api/admin/connectors/mcp/personal-oauth',
    'https://api.example.test/api/admin/connectors/mcp', 'https://api.example.test/api/admin/connectors/mcp/personal-oauth'
  ]);
  for (const [, init] of fetch.mock.calls) expect(init?.body).not.toContain(id);
});
