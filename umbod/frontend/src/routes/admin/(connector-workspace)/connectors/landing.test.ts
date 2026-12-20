import { afterEach, describe, expect, test, vi } from 'vitest';
import type { ConnectorApiItem } from '#lib/admin/connectors.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { summaryFixture } from '#lib/admin/personal-mcp-servers/fixtures.test-support.js';
import { revisionDependencies, revisionPair, submittedConnector } from '#lib/admin/portable-connectors/fixtures.test-support.js';
import { load } from './+page';
import { load as loadPortable } from '../portable-connectors/+page';

type LoadEvent = Parameters<typeof load>[0];

const api = vi.hoisted(() => ({
  list: vi.fn(),
  getNative: vi.fn(),
  settings: vi.fn()
}));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: () => ({
  inventory: { list: api.list },
  configuration: { native: { get: api.settings } },
  capabilities: { get: api.getNative }
}) }));

afterEach(() => vi.resetAllMocks());

function nativeConnector(id: string, displayName: string, publicationStatus: ConnectorApiItem['publication_status']): ConnectorApiItem {
  return { id, display_name: displayName, description: '', extension: { source: 'built-in' }, publication_status: publicationStatus, available_actions: [] };
}

function loadLanding(query = ''): ReturnType<typeof load> {
  return load({ url: new URL(`https://umbod.test/admin/connectors${query}`), fetch: vi.fn() } as unknown as LoadEvent);
}

describe('connector workspace landing', () => {
  test('opens the first visible MCP connector rather than an unconfigured native entry', async (): Promise<void> => {
    api.list.mockResolvedValue({
      native: { status: 'available', connectors: [nativeConnector('setup', 'Aardvark', 'unconfigured'), nativeConnector('zebra', 'Zebra', 'published')] },
      downstream_mcp: { status: 'available', connectors: [{ ...summaryFixture('mcp-z'), display_name: 'Yak' }, { ...summaryFixture('mcp-a'), display_name: 'Alpaca' }] },
      portable: { status: 'available', connectors: [] }
    });

    await expect(loadLanding('?capability=resources')).rejects.toMatchObject({ status: 307, location: '/admin/downstream-mcp-connectors?connector=mcp-a&capability=resources' });
    expect(api.getNative).not.toHaveBeenCalled();
  });

  test('opens MCP when the native inventory fails', async (): Promise<void> => {
    api.list.mockResolvedValue({
      native: { status: 'unavailable' },
      downstream_mcp: { status: 'available', connectors: [summaryFixture('billing')] },
      portable: { status: 'available', connectors: [] }
    });

    await expect(loadLanding()).rejects.toMatchObject({ status: 307, location: '/admin/downstream-mcp-connectors?connector=billing' });
  });

  test('selects native connectors by displayed order unless a deep link names another', async (): Promise<void> => {
    api.list.mockResolvedValue({
      native: { status: 'available', connectors: [nativeConnector('zebra', 'Zebra', 'published'), nativeConnector('alpaca', 'Alpaca', 'published')] },
      downstream_mcp: { status: 'available', connectors: [{ ...summaryFixture(), display_name: 'Bison' }] },
      portable: { status: 'available', connectors: [] }
    });
    api.getNative.mockRejectedValue(new HttpError(503, 'Unavailable', {}));

    await expect(loadLanding()).resolves.toMatchObject({ selectedConnectorId: 'alpaca', selectedDetailFailed: true });
    await expect(loadLanding('?connector=zebra')).resolves.toMatchObject({ selectedConnectorId: 'zebra', selectedDetailFailed: true });
    expect(api.getNative.mock.calls).toEqual([['native', 'alpaca', ['tools', 'prompts', 'resources']], ['native', 'zebra', ['tools', 'prompts', 'resources']]]);
    expect(api.settings).not.toHaveBeenCalled();
  });

  test('reads settings only for explicit unconfigured selection and permits recovery after failure', async (): Promise<void> => {
    api.list.mockResolvedValue({
      native: { status: 'available', connectors: [nativeConnector('setup', 'New connector', 'unconfigured')] },
      downstream_mcp: { status: 'available', connectors: [] },
      portable: { status: 'available', connectors: [] }
    });
    const revision = 'a'.repeat(64);
    api.settings.mockRejectedValueOnce(new HttpError(503, 'Unavailable', {})).mockResolvedValueOnce({
      resource: { kind: 'native', id: 'setup' }, display_name: 'New connector', revision,
      schema: { properties: { workspace: { writeOnly: false, default: 'initial' } }, required: ['workspace'] },
      values: {}, configured_secrets: []
    });
    await expect(loadLanding('?connector=setup')).resolves.toMatchObject({ selectedDetailFailed: true });
    await expect(loadLanding('?connector=setup')).resolves.toMatchObject({
      selectedConnectorId: 'setup',
      connectors: [{ configurationRevision: revision, configurationFields: [{ name: 'workspace', value: 'initial', required: true }] }]
    });
    expect(api.settings).toHaveBeenCalledTimes(2);
    expect(api.getNative).not.toHaveBeenCalled();
  });

  test('keeps native setup on the native route even when the first visible connector is MCP', async (): Promise<void> => {
    api.list.mockResolvedValue({
      native: { status: 'available', connectors: [nativeConnector('setup', 'New native connector', 'unconfigured')] },
      downstream_mcp: { status: 'available', connectors: [summaryFixture()] },
      portable: { status: 'available', connectors: [] }
    });

    await expect(loadLanding('?setup=native')).resolves.toMatchObject({ nativeAvailable: true, unifiedRows: [{ kind: 'mcp' }] });
    expect(api.getNative).not.toHaveBeenCalled();
  });

  test('lands on the configuration route when only a portable submission is present', async (): Promise<void> => {
    api.list.mockResolvedValue({
      native: { status: 'available', connectors: [] },
      downstream_mcp: { status: 'available', connectors: [] },
      portable: { status: 'available', connectors: [submittedConnector] }
    });

    const location = `/admin/portable-connectors?connector=${submittedConnector.connector_id}`;
    await expect(loadLanding()).rejects.toMatchObject({ status: 307, location });
    await expect(loadPortable({ url: new URL(location, 'https://umbod.test'), fetch: vi.fn() } as unknown as Parameters<typeof loadPortable>[0]))
      .resolves.toMatchObject({ selected: { id: submittedConnector.connector_id, kind: 'portable', configured: false } });
    expect(api.getNative).not.toHaveBeenCalled();
  });

  const pin = { connector: submittedConnector.connector_id, ...revisionPair, review_id: revisionDependencies.review_id };

  function loadReview(params: URLSearchParams): ReturnType<typeof loadPortable> {
    api.list.mockResolvedValue({
      native: { status: 'available', connectors: [] },
      downstream_mcp: { status: 'available', connectors: [] },
      portable: { status: 'available', connectors: [submittedConnector] }
    });
    const url = new URL(`https://umbod.test/admin/portable-connectors?${params}`);
    return loadPortable({ url, fetch: vi.fn() } as unknown as Parameters<typeof loadPortable>[0]);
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
    { connector: `portable:${pin.connector}` }, { connector: revisionPair.candidate_revision_id },
    { review_id: 'a'.repeat(63) }, { review_id: pin.review_id.toUpperCase() },
    { candidate_revision_id: pin.expected_active_revision_id }, { expected_active_revision_id: 'invalid' }
  ])('does not open an invalid pin %o', async (invalid): Promise<void> => {
    await expect(loadReview(new URLSearchParams({ ...pin, ...invalid }))).resolves.toMatchObject({
      invalidReview: true, selected: undefined
    });
  });

  test('leaves a genuinely empty mixed inventory unselected', async (): Promise<void> => {
    api.list.mockResolvedValue({
      native: { status: 'available', connectors: [] },
      downstream_mcp: { status: 'available', connectors: [] },
      portable: { status: 'available', connectors: [] }
    });

    await expect(loadLanding()).resolves.toMatchObject({ unifiedRows: [], unavailableKinds: [], nativeAvailable: false });
    expect(api.getNative).not.toHaveBeenCalled();
  });
});
