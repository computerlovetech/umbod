import { expect, test, vi } from 'vitest';
import { AdminApi } from '../infrastructure/admin-api';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration';
import { browserTransport, type Transport, type TransportRequest } from '../infrastructure/transport';
import type { ProviderGroupMappings, ProviderGroupMappingsPatch } from './domain/provider-group-mappings';

const path = '/admin/system-settings/provider-group-mappings';
const first = { external_value: ' Maintain\n\ufeff', group_id: 'team-a' };
const second = { ...first, group_id: 'team-b' };
const saved: ProviderGroupMappings = { mappings: [first, second], source: 'admin_override', revision: 'a'.repeat(64) };
const cleared: ProviderGroupMappings = { mappings: [], source: 'built_in_default', revision: 'b'.repeat(64) };

class RecordingTransport implements Transport {
  readonly requests: TransportRequest<unknown>[] = [];

  constructor(private readonly responses: readonly ProviderGroupMappings[]) {}

  async request<T>(request: TransportRequest<T>): Promise<T> {
    const response = this.responses[this.requests.length];
    this.requests.push(request);
    if (request.requestBody?.kind === 'json') request.requestBody.schema.parse(request.requestBody.value);
    if (!request.outputSchema) throw new Error('Missing response schema');
    return request.outputSchema.parse(response);
  }
}

test('uses the mappings resource with explicit replacements and reset, preserving order and literal values', async (): Promise<void> => {
  const { signal } = new AbortController();
  const set: ProviderGroupMappingsPatch = { operation: 'set', expected_revision: saved.revision, mappings: [second, first] };
  const reversed: ProviderGroupMappings = { source: 'admin_override', mappings: set.mappings, revision: 'c'.repeat(64) };
  const empty: ProviderGroupMappingsPatch = { operation: 'set', expected_revision: reversed.revision, mappings: [] };
  const emptyOverride: ProviderGroupMappings = { source: 'admin_override', mappings: empty.mappings, revision: 'd'.repeat(64) };
  const reset: ProviderGroupMappingsPatch = { operation: 'reset', expected_revision: emptyOverride.revision };
  const transport = new RecordingTransport([saved, reversed, emptyOverride, cleared]);
  const api = new AdminApi(transport).providerGroupMappings;

  await expect(api.get(signal)).resolves.toEqual(saved);
  await expect(api.update(set, signal)).resolves.toEqual(reversed);
  await expect(api.update(empty, signal)).resolves.toEqual(emptyOverride);
  await expect(api.update(reset, signal)).resolves.toEqual(cleared);
  expect(transport.requests.map(({ method, path, signal, requestBody }) => [
    method, path, signal, requestBody?.kind === 'json' ? requestBody.schema.parse(requestBody.value) : undefined
  ])).toEqual([
    ['GET', path, signal, undefined],
    ['PATCH', path, signal, set],
    ['PATCH', path, signal, empty],
    ['PATCH', path, signal, reset]
  ]);
});

test('accepts an empty mapping list before any mappings are saved', async (): Promise<void> => {
  const api = new AdminApi(new RecordingTransport([cleared])).providerGroupMappings;
  await expect(api.get(new AbortController().signal)).resolves.toEqual(cleared);
});

test.each([
  { operation: 'reset', expected_revision: undefined },
  { operation: 'set', mappings: [], expected_revision: undefined },
  { operation: 'set', mappings: [], expected_revision: 'A'.repeat(64) },
  { operation: 'reset', expected_revision: 'a'.repeat(63) },
  { operation: 'reset', mappings: [] },
  { operation: 'set', mappings: [first, first] },
  { operation: 'set', mappings: [{ ...first, group_id: null }] },
  { operation: 'set', mappings: [{ external_value: first.external_value }] },
  { operation: 'set', mappings: [{ ...first, issuer: 'provider' }] },
  { operation: 'set', mappings: [{ ...first, claim: 'team.role' }] },
  { operation: 'set', mappings: [{ ...first, external_value: ' \u001c\u001d\u001e\u001f\u0085 ' }] },
  { operation: 'set', mappings: [{ ...first, group_id: '\u001f' }] },
  { operation: 'set', mappings: [{ ...first, group_id: '' }] }
])('rejects invalid operations before sending a request: %j', async (body): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>();
  const api = new AdminApi(browserTransport({ fetch })).providerGroupMappings;
  await expect(api.update({ expected_revision: saved.revision, ...body } as ProviderGroupMappingsPatch, new AbortController().signal)).rejects.toMatchObject({ direction: 'outbound' });
  expect(fetch).not.toHaveBeenCalled();
});

test.each([
  { ...saved, revision: undefined },
  { ...cleared, revision: 'x'.repeat(64) },
  { ...saved, revision: 'a'.repeat(65) },
  { mappings: [], source: 'unknown_source' },
  { mappings: [], source: 'deployment_default' },
  { mappings: [], source: 'inherited_claim_default' },
  { mappings: [first], source: 'built_in_default' },
  { mappings: [first, first], source: 'admin_override' },
  { mappings: [{ ...first, group_id: null }], source: 'admin_override' },
  { mappings: [{ ...first, external_value: 1 }], source: 'admin_override' },
  { mappings: [{ ...first, issuer: 'provider', claim: 'team.role' }], source: 'admin_override' }
])('rejects invalid responses: %j', async (response): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({ revision: saved.revision, ...response }));
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  const api = new AdminApi(browserTransport({ fetch, configuration })).providerGroupMappings;
  await expect(api.get(new AbortController().signal)).rejects.toMatchObject({ direction: 'inbound' });
});
