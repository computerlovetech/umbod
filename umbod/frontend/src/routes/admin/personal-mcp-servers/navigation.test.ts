import { beforeEach, describe, expect, test, vi } from 'vitest';
import { load as personalLoad } from './+page';
import { load as workspaceLoad } from '../(connector-workspace)/downstream-mcp-connectors/+page';
import { overviewFixture } from '#lib/admin/personal-mcp-servers/setup.test-support.js';
import { serverFixture, summaryFixture } from '#lib/admin/personal-mcp-servers/fixtures.test-support.js';

const api = vi.hoisted(() => ({ list: vi.fn(), get: vi.fn(), overview: vi.fn(), capabilities: { get: vi.fn() } }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: () => ({
  inventory: api, personalServers: { get: api.overview }, capabilities: api.capabilities
}) }));
beforeEach(() => vi.clearAllMocks());

describe('unified MCP administration navigation', () => {
  test.each(['connector=personal&capability=tools', 'capability=prompts', 'connector=%2Funsafe&capability=resources'])('redirects old personal route with safe query: %s', async (query) => {
    const expected = query.includes('unsafe') ? 'capability=resources' : query;
    await expect(async () => personalLoad({ url: new URL(`https://umbod.test/admin/personal-mcp-servers?${query}`) } as never)).rejects.toMatchObject({ status: 307, location: `/admin/downstream-mcp-connectors?${expected}` });
    expect(api.list).not.toHaveBeenCalled();
  });
  test('deep-links personal details without requesting shared catalogues or activations', async () => {
    api.list.mockResolvedValue({ native: { status: 'available', connectors: [] }, portable: { status: 'available', connectors: [] }, downstream_mcp: { status: 'available', connectors: [summaryFixture(), { ...summaryFixture('shared'), authorization_mode: 'shared', auth_mode: 'none' }] } });
    api.overview.mockResolvedValue(overviewFixture());
    const result = await workspaceLoad({ url: new URL('https://umbod.test/admin/downstream-mcp-connectors?connector=personal'), fetch: vi.fn() } as never);
    expect(result).toMatchObject({ selectedConnectorId: 'personal', selectedDetail: serverFixture(), connectors: [summaryFixture(), { connector_id: 'shared' }] });
    expect(result).toMatchObject({ personalOverview: overviewFixture() });
    expect(api.overview).toHaveBeenCalledExactlyOnceWith('personal');
    expect(api.get).not.toHaveBeenCalled();
    expect(api.capabilities.get).not.toHaveBeenCalled();
  });
});
