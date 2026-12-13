import { expect, test, vi } from 'vitest';
import { AdminApi } from './infrastructure/admin-api.js';
import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration.js';
import { browserTransport, HttpError, SchemaValidationError } from './infrastructure/transport.js';

const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
const url = `/api/admin/connectors/mcp/setup/${id}`;
const signal = new AbortController().signal;
const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: 'https://api.example.test/api', mcpBaseUrl: '/mcp' });

test('review and bodyless cancellation stay same-origin and reject unrelated proposals', async (): Promise<void> => {
  const waiting = { status: 'waiting_for_user', setup_id: id, endpoint_url: 'https://provider.test/mcp', display_name: 'Acme', capability_description: 'Search projects', tool_name_prefix: 'Project_Kit', public_path: '/mcp/proxies/work-tools', expires_at: '2030-10-10T12:00:00Z' };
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
  const waiting = { status: 'waiting_for_user', setup_id: id, endpoint_url: 'https://provider.test/mcp', display_name: 'Acme', capability_description: 'Search projects', tool_name_prefix: 'Project_Kit', public_path: '/mcp/proxies/work-tools', expires_at: '2030-10-10T12:00:00Z' };
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({ ...waiting, ...invalid }));
  const api = new AdminApi(browserTransport({ configuration, fetch })).mcpSetup;
  await expect(api.get(id, signal)).rejects.toBeInstanceOf(SchemaValidationError);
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
