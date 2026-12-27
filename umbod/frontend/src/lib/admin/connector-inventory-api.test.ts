import { expect, test, vi } from 'vitest';
import type { ConnectorInventory } from './connector-inventory';
import { AdminApi } from './infrastructure/admin-api';
import { SchemaValidationError, type TransportRequest } from './infrastructure/transport';
import { inventorySummaryFixture, serverFixture, summaryFixture } from './personal-mcp-servers/fixtures.test-support';
import { pendingInstallation, submittedConnector } from './sdk-connectors/fixtures.test-support';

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

const { connector_id: id, name: display_name, ...sdkFields } = submittedConnector;
const sdk = { id, display_name, ...sdkFields };
const downstreamGroup = { kind: 'downstream_mcp', status: 'available', connectors: [] };

test('preserves installed identity in inventory and detail but rejects local paths', async (): Promise<void> => {
  const installation = pendingInstallation;
  const { inventory } = harness({ items: [
    { kind: 'sdk', status: 'available', connectors: [{ ...sdk, installation }] }
  ] });
  const expected = { ...submittedConnector, installation };
  expect((await inventory.list()).sdk).toStrictEqual({ status: 'available', connectors: [expected] });
  await expect(harness(expected).inventory.get('sdk', id)).resolves.toStrictEqual(expected);
  const unsafe = { ...installation, directory: '/tmp/Greeter' };
  await expect(harness({ ...expected, installation: unsafe }).inventory.get('sdk', id)).rejects.toThrow(SchemaValidationError);
  const legacy = await harness({ ...submittedConnector, installation: null }).inventory.get('sdk', id);
  expect(legacy.installation).toBeUndefined();
});

test.each(['unconfigured', 'draft', 'published', 'unpublished'])('reads %s with independently authorized actions and approved image', async (status): Promise<void> => {
  const metadata = { status, ready: status === 'draft', configured: status !== 'unconfigured', available_actions: ['configure'], icon_data_url: 'data:image/svg+xml;base64,PHN2Zy8+' };
  const expected = { ...submittedConnector, ...metadata };
  const group = { kind: 'sdk', status: 'available', connectors: [{ ...sdk, ...metadata }] };
  await expect(harness({ items: [group] }).inventory.listKind('sdk')).resolves.toStrictEqual({ status: 'available', connectors: [expected] });
  await expect(harness(expected).inventory.get('sdk', id)).resolves.toStrictEqual(expected);
});

test.each([
  { status: 'inactive' }, { ready: undefined }, { available_actions: undefined }, { available_actions: ['delete'] },
  { icon_data_url: 'https://external.test/icon.svg' }, { icon_data_url: '<svg/>' }, { icon_data_url: 'data:image/svg+xml;base64,<svg/>' }
])('rejects invalid SDK identity metadata %o without hiding other inventory', async (metadata): Promise<void> => {
  const group = { kind: 'sdk', status: 'available', connectors: [{ ...sdk, ...metadata }] };
  const result = await harness({ items: [group, downstreamGroup] }).inventory.list();
  expect(result.sdk.status).toBe('unavailable');
  expect(result.downstream_mcp.status).toBe('available');
  await expect(harness({ ...submittedConnector, ...metadata }).inventory.get('sdk', id)).rejects.toThrow(SchemaValidationError);
});

test('loads extended summaries and ignores future kinds', async (): Promise<void> => {
  const { inventory, calls } = harness({ extra: true, items: [
    { kind: 'future', status: 'available', connectors: [{}] },
    { kind: 'sdk', status: 'available', connectors: [{ ...sdk, extra: true }] },
    { kind: 'downstream_mcp', status: 'available', connectors: [{ ...inventorySummaryFixture(), extra: true }] }
  ] });
  expect(await inventory.list()).toStrictEqual({
    downstream_mcp: { status: 'available', connectors: [summaryFixture()] },
    sdk: { status: 'available', connectors: [submittedConnector] }
  });
  expect(calls).toMatchObject([{ method: 'GET', path: '/admin/connectors/inventory' }]);
});

test.each([
  { reason: 'missing', groups: [] },
  { reason: 'unavailable', groups: [{ kind: 'downstream_mcp', status: 'unavailable' }] },
  { reason: 'duplicate', groups: [downstreamGroup, downstreamGroup] },
  { reason: 'detail', groups: [{ kind: 'downstream_mcp', status: 'available', connectors: [{ ...serverFixture(), id: 'personal' }] }] }
])('isolates a $reason downstream group', async ({ groups }): Promise<void> => {
  const { inventory } = harness({ items: [...groups, { kind: 'sdk', status: 'available', connectors: [sdk] }] });
  expect(await inventory.list()).toStrictEqual({
    downstream_mcp: { status: 'unavailable' },
    sdk: { status: 'available', connectors: [submittedConnector] }
  });
});

test.each([
  { kind: 'downstream_mcp', item: inventorySummaryFixture(), expected: summaryFixture() },
  { kind: 'sdk', item: sdk, expected: submittedConnector }
] as const)('requests only the available $kind group', async ({ kind, item, expected }): Promise<void> => {
  const { inventory, calls } = harness({ items: [{ kind, status: 'available', connectors: [item] }] });
  expect(await inventory.listKind(kind)).toStrictEqual({ status: 'available', connectors: [expected] });
  expect(calls).toMatchObject([{ method: 'GET', path: `/admin/connectors/inventory?kind=${kind}` }]);
});

test.each([
  { items: [] },
  { items: [{ kind: 'downstream_mcp', status: 'unavailable' }] },
  { items: [{ ...downstreamGroup, kind: 'sdk', connectors: [] }] },
  { items: [downstreamGroup, downstreamGroup] },
  { items: [downstreamGroup, { kind: 'future' }] },
  { items: [{ ...downstreamGroup, connectors: [{ ...inventorySummaryFixture(), display_name: false }] }] }
])('rejects filtered inventory without exactly one requested available group: $items', async ({ items }): Promise<void> => {
  await expect(harness({ items }).inventory.listKind('downstream_mcp')).rejects.toMatchObject({ direction: 'inbound' });
});

test.each([
  { kind: 'downstream_mcp', id: 'personal', item: serverFixture() },
  { kind: 'sdk', id: submittedConnector.connector_id, item: submittedConnector }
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
  await expect(new AdminApi({ request }).inventory.get('downstream_mcp', '..')).rejects.toMatchObject({ direction: 'outbound' });
  expect(request).not.toHaveBeenCalled();
});
