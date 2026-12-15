import { expect, test, vi } from 'vitest';
import type { ConnectorInventory } from './connector-inventory';
import { AdminApi } from './infrastructure/admin-api';
import { SchemaValidationError, type TransportRequest } from './infrastructure/transport';
import { serverFixture, summaryFixture } from './personal-mcp-servers/fixtures.test-support';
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

test('loads one inventory, normalizes nulls and isolates invalid and missing sections', async (): Promise<void> => {
  const { inventory, calls } = harness({
    native: { status: 'available', connectors: [native] },
    downstream_mcp: { status: 'available', connectors: [serverFixture()] }
  });
  const result = await inventory.list();
  expect(calls).toMatchObject([{ method: 'GET', path: '/admin/connectors/inventory' }]);
  expect(result).toStrictEqual({
    native: { status: 'available', connectors: [{ ...native, icon_data_url: undefined }] },
    downstream_mcp: { status: 'unavailable' }, portable: { status: 'unavailable' }
  });
});

test.each([
  { kind: 'native', item: native },
  { kind: 'downstream_mcp', item: summaryFixture() },
  { kind: 'portable', item: submittedConnector }
] as const)('requests only the available $kind section', async ({ kind, item }): Promise<void> => {
  const { inventory, calls } = harness({ [kind]: { status: 'available', connectors: [item] } });
  const result = await inventory.listKind(kind);
  expect(result.connectors).toHaveLength(1);
  expect(calls).toMatchObject([{ method: 'GET', path: `/admin/connectors/inventory?kind=${kind}` }]);
  await expect(harness({ [kind]: { status: 'unavailable' } }).inventory.listKind(kind)).rejects.toMatchObject({ direction: 'inbound' });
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
