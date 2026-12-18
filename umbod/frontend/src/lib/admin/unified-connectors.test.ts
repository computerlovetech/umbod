import { inventorySchema, type Inventory } from './connector-inventory';
import { describe, expect, test, vi } from 'vitest';
import { type ConnectorApiItem } from './connectors.js';
import { HttpError, SchemaValidationError } from './infrastructure/transport.js';
import { summaryFixture } from './personal-mcp-servers/fixtures.test-support.js';
import { connectorWorkspaceHref, connectorWorkspacePath, loadUnifiedConnectorInventory } from './unified-connectors.js';
import { submittedConnector } from './portable-connectors/fixtures.test-support.js';

test('matches encoded connector workspace pathnames before resolving shallow navigation', (): void => {
  expect(connectorWorkspacePath(new URL('https://umbod.test/admin/%63onnectors?connector=calendar'))).toBe('admin/connectors');
});

type InventoryApi = Parameters<typeof loadUnifiedConnectorInventory>[0];

function nativeConnector(id: string, name: string, status: ConnectorApiItem['publication_status']): ConnectorApiItem {
  return { id, display_name: name, description: 'Connector', extension: { source: 'built-in' }, publication_status: status, available_actions: [] };
}

function inventoryApi(overrides: Partial<Inventory>): InventoryApi {
  const empty = { status: 'available' as const, connectors: [] };
  return { inventory: { list: vi.fn(async (): Promise<Inventory> => ({
    native: empty, downstream_mcp: empty, portable: empty, ...overrides
  })) } };
}

describe('loadUnifiedConnectorInventory', () => {
  test('sorts the mixed inventory and reserves unconfigured native connectors for setup', async (): Promise<void> => {
    const api = inventoryApi({
      native: { status: 'available', connectors: [nativeConnector('same', 'Zulu', 'published'), nativeConnector('setup', 'Setup', 'unconfigured')] },
      downstream_mcp: { status: 'available', connectors: [{ ...summaryFixture('same'), display_name: 'Middle', icon_url: 'https://example.com/icon.svg' }] }
    });
    const { inventory, native } = await loadUnifiedConnectorInventory(api);
    expect(api.inventory.list).toHaveBeenCalledTimes(1);
    expect(inventory).toEqual({
      unifiedRows: [
        { kind: 'mcp', id: 'same', name: 'Middle', status: 'Unpublished', iconDataUrl: 'https://example.com/icon.svg' },
        { kind: 'native', id: 'same', name: 'Zulu', status: 'Published' }
      ],
      unavailableKinds: [], nativeAvailable: true
    });
    expect(native.connectors.map((connector) => connector.id)).toEqual(['same', 'setup']);
  });

  test('reports operational failure without losing available rows', async (): Promise<void> => {
    const api = inventoryApi({
      native: { status: 'unavailable' },
      downstream_mcp: { status: 'available', connectors: [summaryFixture()] }
    });
    const { inventory } = await loadUnifiedConnectorInventory(api);
    expect(inventory.unavailableKinds).toEqual(['native']);
    expect(inventory.nativeAvailable).toBe(false);
    expect(inventory.unifiedRows.map((row) => row.kind)).toEqual(['mcp']);
  });

  test('isolates invalid upstream payloads without losing healthy inventory', async (): Promise<void> => {
    const api = inventoryApi(inventorySchema.parse({ items: [
      { kind: 'native', status: 'available', connectors: [nativeConnector('native', 'Native', 'published')] },
      { kind: 'portable', status: 'available', connectors: [{ id: submittedConnector.connector_id, display_name: submittedConnector.name, description: '', configured: false, status: 'active' }] },
      { kind: 'downstream_mcp' }
    ] }));
    const { inventory } = await loadUnifiedConnectorInventory(api);
    expect(inventory.unavailableKinds).toEqual(['mcp', 'portable']);
    expect(inventory.unifiedRows.map((row) => row.name)).toEqual(['Native']);
  });

  test('lists a submitted connector before configuration and preserves only supported capabilities in its links', async (): Promise<void> => {
    const api = inventoryApi({ portable: { status: 'available', connectors: [submittedConnector] } });
    const { inventory } = await loadUnifiedConnectorInventory(api);
    expect(inventory.unifiedRows).toEqual([{
      kind: 'portable', id: submittedConnector.connector_id, name: submittedConnector.name,
      description: submittedConnector.description, configured: false
    }]);
    const [row] = inventory.unifiedRows;
    const configuration = `/admin/portable-connectors?connector=${submittedConnector.connector_id}`;
    expect(connectorWorkspaceHref(row, null)).toBe(configuration);
    expect(connectorWorkspaceHref(row, 'tools')).toBe(`${configuration}&capability=tools`);
    expect(connectorWorkspaceHref(row, 'prompts')).toBe(`${configuration}&capability=prompts`);
    expect(connectorWorkspaceHref(row, 'resources')).toBe(`${configuration}&capability=resources`);
  });

  test('a portable connector lookup failure leaves the available kinds intact', async (): Promise<void> => {
    const api = inventoryApi({
      native: { status: 'available', connectors: [nativeConnector('native', 'Native', 'published')] },
      portable: { status: 'unavailable' }
    });
    const { inventory } = await loadUnifiedConnectorInventory(api);
    expect(inventory.unavailableKinds).toEqual(['portable']);
    expect(inventory.unifiedRows.map((row) => row.kind)).toEqual(['native']);
  });

  test.each([new HttpError(503, 'Unavailable', {}), new SchemaValidationError('inbound', []), new SyntaxError()])('handles collection failure %s', async (error): Promise<void> => {
    const { inventory } = await loadUnifiedConnectorInventory({ inventory: { list: async () => { throw error; } } });
    expect(inventory.unavailableKinds).toEqual(['native', 'mcp', 'portable']);
  });

  test('propagates unexpected inventory errors', async (): Promise<void> => {
    const error = new Error('Unexpected');
    const api = { inventory: { list: async (): Promise<never> => { throw error; } } };
    await expect(loadUnifiedConnectorInventory(api)).rejects.toBe(error);
  });
});
