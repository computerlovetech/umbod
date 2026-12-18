import { expect, test, vi } from 'vitest';
import type { ConnectorInventory } from './connector-inventory';
import { AdminApi } from './infrastructure/admin-api';
import { SchemaValidationError, type TransportRequest } from './infrastructure/transport';
import { inventorySummaryFixture, serverFixture, summaryFixture } from './personal-mcp-servers/fixtures.test-support';
import { submittedConnector } from './portable-connectors/fixtures.test-support';

function harness(payload: unknown): { inventory: ConnectorInventory; calls: TransportRequest<unknown>[] } {
  const calls: TransportRequest<unknown>[] = [];
  const { inventory } = new AdminApi({
    request<T>(request: TransportRequest<T>): Promise<T> {
      calls.push(request);
      if (!request.outputSchema) throw new Error('Missing inventory schema');
      const result = request.outputSchema.safeParse(payload);
      if (!result.success) return Promise.reject(new SchemaValidationError('inbound', result.error.issues));
      return Promise.resolve(result.data);
    }
  });
  return { inventory, calls };
}

const native = {
  id: 'a b/c', display_name: 'Native', description: '', extension: { source: 'built-in' },
  publication_status: 'published', available_actions: [], icon_data_url: null
};

const { connector_id: id, name: display_name, ...portableFields } = submittedConnector;
const portable = { id, display_name, ...portableFields };
const downstreamGroup = { kind: 'downstream_mcp', status: 'available', connectors: [] };
const nativeGroup = { kind: 'native', status: 'available', connectors: [native] };

test('loads extended summaries and ignores future kinds and unknown actions', async (): Promise<void> => {
  const { inventory, calls } = harness({ extra: true, items: [
    { kind: 'future', status: 'available', connectors: [{}] },
    { kind: 'portable', status: 'available', connectors: [{ ...portable, extra: true }] },
    { ...nativeGroup, extra: true, connectors: [{ ...native, available_actions: ['publish', 'future'], extra: true }] },
    { kind: 'downstream_mcp', status: 'available', connectors: [{ ...inventorySummaryFixture(), extra: true }] }
  ] });
  expect(await inventory.list()).toStrictEqual({
    native: { status: 'available', connectors: [{ ...native, icon_data_url: undefined, available_actions: ['publish'] }] },
    downstream_mcp: { status: 'available', connectors: [summaryFixture()] },
    portable: { status: 'available', connectors: [submittedConnector] }
  });
  expect(calls).toMatchObject([{ method: 'GET', path: '/admin/connectors/inventory' }]);
});

test.each([
  { reason: 'missing', groups: [] },
  { reason: 'unavailable', groups: [{ kind: 'downstream_mcp', status: 'unavailable' }] },
  { reason: 'duplicate', groups: [downstreamGroup, downstreamGroup] },
  { reason: 'detail', groups: [{ kind: 'downstream_mcp', status: 'available', connectors: [{ ...serverFixture(), id: 'personal' }] }] }
])('isolates a $reason downstream group', async ({ groups }): Promise<void> => {
  const { inventory } = harness({ items: [nativeGroup, ...groups, { kind: 'portable', status: 'available', connectors: [portable] }] });
  expect(await inventory.list()).toStrictEqual({
    native: { status: 'available', connectors: [{ ...native, icon_data_url: undefined }] },
    downstream_mcp: { status: 'unavailable' },
    portable: { status: 'available', connectors: [submittedConnector] }
  });
});

test.each([
  { kind: 'native', item: native, expected: { ...native, icon_data_url: undefined } },
  { kind: 'downstream_mcp', item: inventorySummaryFixture(), expected: summaryFixture() },
  { kind: 'portable', item: portable, expected: submittedConnector }
] as const)('requests only the available $kind group', async ({ kind, item, expected }): Promise<void> => {
  const { inventory, calls } = harness({ items: [{ kind, status: 'available', connectors: [item] }] });
  expect(await inventory.listKind(kind)).toStrictEqual({ status: 'available', connectors: [expected] });
  expect(calls).toMatchObject([{ method: 'GET', path: `/admin/connectors/inventory?kind=${kind}` }]);
});

test.each([
  { items: [] },
  { items: [{ kind: 'native', status: 'unavailable' }] },
  { items: [{ ...nativeGroup, kind: 'portable', connectors: [] }] },
  { items: [nativeGroup, nativeGroup] },
  { items: [nativeGroup, { kind: 'future' }] },
  { items: [{ ...nativeGroup, connectors: [{ ...native, available_actions: [false] }] }] }
])('rejects filtered inventory without exactly one requested available group: $items', async ({ items }): Promise<void> => {
  await expect(harness({ items }).inventory.listKind('native')).rejects.toMatchObject({ direction: 'inbound' });
});

test.each([
  { kind: 'native', id: native.id, item: native },
  { kind: 'downstream_mcp', id: 'personal', item: serverFixture() },
  { kind: 'portable', id: submittedConnector.connector_id, item: submittedConnector }
] as const)('validates the direct $kind detail and its identity', async ({ kind, id, item }): Promise<void> => {
  const { inventory, calls } = harness(item);
  const { signal } = new AbortController();
  await inventory.get(kind, id, signal);
  expect(calls).toMatchObject([{ method: 'GET', path: `/admin/connectors/inventory/${kind}/${encodeURIComponent(id)}`, signal }]);
  await expect(inventory.get(kind, 'other')).rejects.toMatchObject({ direction: 'inbound' });
  await expect(harness({ ...item, extra: true }).inventory.get(kind, id)).rejects.toMatchObject({ direction: 'inbound' });
});

test('rejects invalid detail identifiers before transport', async (): Promise<void> => {
  const request = vi.fn();
  await expect(new AdminApi({ request }).inventory.get('native', '..')).rejects.toMatchObject({ direction: 'outbound' });
  expect(request).not.toHaveBeenCalled();
});
