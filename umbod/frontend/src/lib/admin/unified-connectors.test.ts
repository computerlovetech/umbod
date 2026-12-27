import { inventorySchema, type Inventory } from './connector-inventory';
import { describe, expect, test, vi } from 'vitest';
import { HttpError, SchemaValidationError } from './infrastructure/transport.js';
import { inventorySummaryFixture, summaryFixture } from './personal-mcp-servers/fixtures.test-support.js';
import { connectorWorkspaceHref, connectorWorkspacePath, loadUnifiedConnectorInventory } from './unified-connectors.js';
import { submittedConnector } from './sdk-connectors/fixtures.test-support.js';

test('matches encoded connector workspace pathnames before resolving shallow navigation', (): void => {
  expect(connectorWorkspacePath(new URL('https://umbod.test/admin/%63onnectors?connector=calendar'))).toBe('admin/connectors');
});

type InventoryApi = Parameters<typeof loadUnifiedConnectorInventory>[0];

function inventoryApi(overrides: Partial<Inventory>): InventoryApi {
  const empty = { status: 'available' as const, connectors: [] };
  return { inventory: { list: vi.fn(async (): Promise<Inventory> => ({
    downstream_mcp: empty, sdk: empty, ...overrides
  })) } };
}

describe('loadUnifiedConnectorInventory', () => {
  test('sorts mixed inventory without conflating identical IDs', async (): Promise<void> => {
    const id = submittedConnector.connector_id;
    const downstream = { ...summaryFixture(id), display_name: 'Zulu', icon_url: 'https://example.com/icon.svg' };
    const api = inventoryApi({
      downstream_mcp: { status: 'available', connectors: [downstream] },
      sdk: { status: 'available', connectors: [{ ...submittedConnector, name: 'Alpha' }] }
    });
    const { inventory, mcp } = await loadUnifiedConnectorInventory(api);
    expect(api.inventory.list).toHaveBeenCalledTimes(1);
    expect(inventory.unifiedRows).toMatchObject([
      { kind: 'sdk', id, name: 'Alpha', status: 'unconfigured' },
      { kind: 'mcp', id, name: 'Zulu', status: 'Unpublished', iconDataUrl: downstream.icon_url }
    ]);
    expect(inventory.unavailableKinds).toEqual([]);
    expect(mcp.connectors).toEqual([downstream]);
  });

  test('reports operational failure without losing available rows', async (): Promise<void> => {
    const api = inventoryApi({
      downstream_mcp: { status: 'unavailable' },
      sdk: { status: 'available', connectors: [submittedConnector] }
    });
    const { inventory } = await loadUnifiedConnectorInventory(api);
    expect(inventory.unavailableKinds).toEqual(['mcp']);
    expect(inventory.unifiedRows.map((row) => row.kind)).toEqual(['sdk']);
  });

  test('isolates invalid upstream payloads without losing healthy inventory', async (): Promise<void> => {
    const api = inventoryApi(inventorySchema.parse({ items: [
      { kind: 'downstream_mcp', status: 'available', connectors: [inventorySummaryFixture()] },
      { kind: 'sdk', status: 'available', connectors: [{ id: submittedConnector.connector_id, display_name: submittedConnector.name, description: '', configured: false, status: 'active' }] }
    ] }));
    const { inventory } = await loadUnifiedConnectorInventory(api);
    expect(inventory.unavailableKinds).toEqual(['sdk']);
    expect(inventory.unifiedRows.map((row) => row.name)).toEqual([summaryFixture().display_name]);
  });

  test('lists a submitted connector before configuration and preserves only supported capabilities in its links', async (): Promise<void> => {
    const api = inventoryApi({ sdk: { status: 'available', connectors: [submittedConnector] } });
    const { inventory } = await loadUnifiedConnectorInventory(api);
    expect(inventory.unifiedRows).toEqual([{
      kind: 'sdk', id: submittedConnector.connector_id, name: submittedConnector.name,
      description: submittedConnector.description, configured: false, ready: false, status: 'unconfigured', availableActions: ['configure']
    }]);
    const [row] = inventory.unifiedRows;
    const configuration = `/admin/sdk-connectors?connector=${submittedConnector.connector_id}`;
    expect(connectorWorkspaceHref(row, null)).toBe(configuration);
    expect(connectorWorkspaceHref(row, 'tools')).toBe(`${configuration}&capability=tools`);
    expect(connectorWorkspaceHref(row, 'prompts')).toBe(`${configuration}&capability=prompts`);
    expect(connectorWorkspaceHref(row, 'resources')).toBe(`${configuration}&capability=resources`);
  });

  test('an SDK connector lookup failure leaves the available kinds intact', async (): Promise<void> => {
    const api = inventoryApi({
      downstream_mcp: { status: 'available', connectors: [summaryFixture()] },
      sdk: { status: 'unavailable' }
    });
    const { inventory } = await loadUnifiedConnectorInventory(api);
    expect(inventory.unavailableKinds).toEqual(['sdk']);
    expect(inventory.unifiedRows.map((row) => row.kind)).toEqual(['mcp']);
  });

  test.each([new HttpError(503, 'Unavailable', {}), new SchemaValidationError('inbound', []), new SyntaxError()])('handles collection failure %s', async (error): Promise<void> => {
    const { inventory } = await loadUnifiedConnectorInventory({ inventory: { list: async () => { throw error; } } });
    expect(inventory.unavailableKinds).toEqual(['mcp', 'sdk']);
  });

  test('propagates unexpected inventory errors', async (): Promise<void> => {
    const error = new Error('Unexpected');
    const api = { inventory: { list: async (): Promise<never> => { throw error; } } };
    await expect(loadUnifiedConnectorInventory(api)).rejects.toBe(error);
  });
});
