import { expect, test, vi } from 'vitest';
import { AdminApi } from '../infrastructure/admin-api';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration';
import { browserTransport, type Transport, type TransportRequest } from '../infrastructure/transport';
import type { SettingDraft } from './domain/boolean-setting';

const approval = 'require_mcp_file_deletion_approval';
const target = {
  key: approval, schema: { type: 'boolean', extra: true }, value: false,
  source: 'deployment_default', available_actions: ['set', 'future', 'reset'], extra: 'ignored'
};
const response = { namespace: 'filesystem', revision: 'original', settings: [target] };

class RecordingTransport implements Transport {
  readonly requests: TransportRequest<unknown>[] = [];

  constructor(private readonly payload: unknown) {}

  request<T>(request: TransportRequest<T>): Promise<T> {
    this.requests.push(request);
    if (request.requestBody?.kind === 'json') request.requestBody.schema.parse(request.requestBody.value);
    if (!request.outputSchema) throw new Error('Missing response schema');
    return Promise.resolve(request.outputSchema.parse(this.payload));
  }
}

test.each([
  ['filesystem', approval],
  ['filesystem-mcp', 'enabled'],
  ['portable-connectors', 'enabled']
])('reads only the target and sends one conditional edit for %s', async (namespace, key): Promise<void> => {
  const unrelated = { key: 'future', schema: { type: 'string' }, value: 'new' };
  const transport = new RecordingTransport({ ...response, namespace, extra: true, settings: [unrelated, { ...target, key }] });
  const api = new AdminApi(transport);
  const route = namespace === 'portable-connectors' ? api.portableConnectorSettings
    : namespace === 'filesystem' ? api.filesystemSettings.approval : api.filesystemSettings.mcp;
  const { signal } = new AbortController();
  const saved = await route.get(signal);
  expect(saved).toEqual({ revision: 'original', source: 'deployment_default', value: false, canSet: true, canReset: namespace === 'filesystem' });
  await expect(route.update({ revision: saved.revision, operation: 'set', value: false }, signal)).resolves.toEqual(saved);
  const path = `/admin/system-settings/${namespace}`;
  expect(transport.requests).toMatchObject([
    { method: 'GET', path, signal },
    { method: 'PATCH', path, signal, requestBody: { kind: 'json' } }
  ]);
  const body = transport.requests[1].requestBody;
  expect(body?.kind === 'json' && body.value).toEqual({
    expected_revision: 'original', operations: [{ key, operation: 'set', value: false }]
  });
});

test('sends a reset without a value and ignores unknown actions', async (): Promise<void> => {
  const transport = new RecordingTransport({ ...response, settings: [{ ...target, available_actions: ['reset', 'future'] }] });
  const route = new AdminApi(transport).filesystemSettings.approval;
  const { signal } = new AbortController();
  const saved = await route.get(signal);
  expect(saved).toMatchObject({ canSet: false, canReset: true });
  await route.update({ revision: saved.revision, operation: 'reset' }, signal);
  const body = transport.requests[1].requestBody;
  expect(body?.kind === 'json' && body.value).toEqual({ expected_revision: 'original', operations: [{ key: approval, operation: 'reset' }] });
});

test.each([
  { operation: 'set', value: 'false' },
  { operation: 'reset', value: false },
  { operation: 'set' },
  { operation: 'set', value: false, revision: '' }
])('rejects invalid drafts before contacting the API: %j', async (operation): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>();
  const route = new AdminApi(browserTransport({ fetch })).filesystemSettings.approval;
  const draft = { revision: 'original', ...operation } as SettingDraft;
  await expect(route.update(draft, new AbortController().signal)).rejects.toMatchObject({ direction: 'outbound' });
  expect(fetch).not.toHaveBeenCalled();
});

test('does not send reset for a set-only namespace', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>();
  const route = new AdminApi(browserTransport({ fetch })).filesystemSettings.mcp;
  await expect(route.update({ revision: 'original', operation: 'reset' }, new AbortController().signal))
    .rejects.toMatchObject({ direction: 'outbound' });
  expect(fetch).not.toHaveBeenCalled();
});

test.each([
  { namespace: 'unknown' },
  { revision: '' },
  { revision: 1 },
  { settings: [{ ...target, key: 'different' }] },
  { settings: [target, { key: approval }] },
  { settings: [{ ...target, schema: { type: 'string' } }] },
  { settings: [{ ...target, value: 'false' }] },
  { settings: [{ ...target, source: 'unknown' }] },
  { settings: [{ ...target, available_actions: [false] }] }
])('rejects an unsafe target snapshot: %j', async (invalid): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({ ...response, ...invalid }));
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  const route = new AdminApi(browserTransport({ fetch, configuration })).filesystemSettings.approval;
  await expect(route.get(new AbortController().signal)).rejects.toMatchObject({ direction: 'inbound' });
});
