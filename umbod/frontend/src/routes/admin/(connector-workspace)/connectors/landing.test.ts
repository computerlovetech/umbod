import { afterEach, describe, expect, test, vi } from 'vitest';
import type { ConnectorInventory } from '#lib/admin/connector-inventory.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { summaryFixture } from '#lib/admin/personal-mcp-servers/fixtures.test-support.js';
import { revisionDependencies, revisionPair, submittedConnector } from '#lib/admin/sdk-connectors/fixtures.test-support.js';
import { load } from './+page';
import { load as loadSdk } from '../sdk-connectors/+page';

type LoadEvent = Parameters<typeof load>[0];

const api = vi.hoisted(() => ({ list: vi.fn<ConnectorInventory['list']>() }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: () => ({ inventory: api }) }));

afterEach(() => vi.resetAllMocks());

function loadLanding(query: string): ReturnType<typeof load> {
  return load({ url: new URL(`https://umbod.test/admin/connectors${query}`), fetch: vi.fn() } as unknown as LoadEvent);
}

describe('connector workspace landing', () => {
  test.each(['?connector=billing', '?setup=unknown'])('rejects unsupported selection or setup links without opening another provider: %s', async (query): Promise<void> => {
    await expect(loadLanding(query)).rejects.toMatchObject({ status: 404 });
    expect(api.list).not.toHaveBeenCalled();
  });

  test('opens the first visible connector by display name and preserves the capability', async (): Promise<void> => {
    api.list.mockResolvedValue({
      downstream_mcp: { status: 'available', connectors: [{ ...summaryFixture('mcp-z'), display_name: 'Yak' }, { ...summaryFixture('mcp-a'), display_name: 'Alpaca' }] },
      sdk: { status: 'available', connectors: [submittedConnector] }
    });

    await expect(loadLanding('?capability=resources')).rejects.toMatchObject({ status: 307, location: '/admin/downstream-mcp-connectors?connector=mcp-a&capability=resources' });
  });

  test('opens MCP when the SDK inventory fails', async (): Promise<void> => {
    api.list.mockResolvedValue({
      downstream_mcp: { status: 'available', connectors: [summaryFixture('billing')] },
      sdk: { status: 'unavailable' }
    });

    await expect(loadLanding('')).rejects.toMatchObject({ status: 307, location: '/admin/downstream-mcp-connectors?connector=billing' });
  });

  test('opens a configured submission by immutable ID when MCP is unavailable', async (): Promise<void> => {
    api.list.mockResolvedValue({
      downstream_mcp: { status: 'unavailable' },
      sdk: { status: 'available', connectors: [{ ...submittedConnector, configured: true, status: 'draft' }] }
    });
    await expect(loadLanding('?capability=prompts')).rejects.toMatchObject({
      status: 307, location: `/admin/sdk-connectors?connector=${submittedConnector.connector_id}&capability=prompts`
    });
  });

  test('lands on the configuration route when only an SDK submission is present', async (): Promise<void> => {
    api.list.mockResolvedValue({
      downstream_mcp: { status: 'available', connectors: [] },
      sdk: { status: 'available', connectors: [submittedConnector] }
    });

    const location = `/admin/sdk-connectors?connector=${submittedConnector.connector_id}`;
    await expect(loadLanding('')).rejects.toMatchObject({ status: 307, location });
    await expect(loadSdk({ url: new URL(location, 'https://umbod.test'), fetch: vi.fn() } as unknown as Parameters<typeof loadSdk>[0]))
      .resolves.toMatchObject({ selected: { id: submittedConnector.connector_id, kind: 'sdk', configured: false } });
  });

  const pin = { connector: submittedConnector.connector_id, ...revisionPair, review_id: revisionDependencies.review_id };

  function loadReview(params: URLSearchParams): ReturnType<typeof loadSdk> {
    api.list.mockResolvedValue({
      downstream_mcp: { status: 'available', connectors: [] },
      sdk: { status: 'available', connectors: [submittedConnector] }
    });
    const url = new URL(`https://umbod.test/admin/sdk-connectors?${params}`);
    return loadSdk({ url, fetch: vi.fn() } as unknown as Parameters<typeof loadSdk>[0]);
  }

  test('selects only the connector and immutable evidence named in a revision link', async (): Promise<void> => {
    await expect(loadReview(new URLSearchParams(pin))).resolves.toMatchObject({
      invalidReview: false, selected: { id: pin.connector }, revisionPin: pin
    });
  });

  test.each(Object.entries(pin))('rejects duplicate or missing %s without selecting a fallback', async (key, value): Promise<void> => {
    const params = new URLSearchParams(pin);
    params.append(key, value);
    await expect(loadReview(params)).resolves.toMatchObject({ invalidReview: true, selected: undefined });
    params.delete(key);
    await expect(loadReview(params)).resolves.toMatchObject({ invalidReview: true, selected: undefined });
  });

  test.each([
    { connector: `sdk:${pin.connector}` }, { connector: revisionPair.candidate_revision_id },
    { review_id: 'a'.repeat(63) }, { review_id: pin.review_id.toUpperCase() },
    { candidate_revision_id: pin.expected_active_revision_id }, { expected_active_revision_id: 'invalid' }
  ])('does not open an invalid pin %o', async (invalid): Promise<void> => {
    await expect(loadReview(new URLSearchParams({ ...pin, ...invalid }))).resolves.toMatchObject({
      invalidReview: true, selected: undefined
    });
  });

  test('opens the MCP setup owner without a selection for empty inventory or a failed read', async (): Promise<void> => {
    api.list.mockResolvedValueOnce({
      downstream_mcp: { status: 'available', connectors: [] },
      sdk: { status: 'available', connectors: [] }
    }).mockRejectedValueOnce(new HttpError(503, 'Unavailable', {}));

    await expect(loadLanding('?capability=tools')).rejects.toMatchObject({ status: 307, location: '/admin/downstream-mcp-connectors?capability=tools' });
    await expect(loadLanding('')).rejects.toMatchObject({ status: 307, location: '/admin/downstream-mcp-connectors' });
  });
});
