import { expect, test, vi } from 'vitest';
import { browserTransport, type TransportRequest } from '../infrastructure/transport.js';
import { approvalSchema, nativeReviewSchema } from './domain.js';
import { NativeSetupRoute } from './route.js';

const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
const path = `/admin/connector-proposals/${id}`;
const signal = new AbortController().signal;
const ready = { status: 'ready', connector_id: 'catalog' };

test('only sends credentials in the protected approval body', async (): Promise<void> => {
  const calls: TransportRequest<unknown>[] = [];
  const setup = new NativeSetupRoute({
    request<T>(request: TransportRequest<T>): Promise<T> {
      calls.push(request);
      if (!request.outputSchema) throw new Error('Missing schema');
      return Promise.resolve(request.outputSchema.parse(ready));
    }
  });
  const approval = { settings: { token: 'test-value' } };
  await setup.get(id, signal);
  await setup.approve(id, approval, signal);
  await setup.cancel(id, signal);
  const base = { outputSchema: nativeReviewSchema, privateSameOrigin: true, signal };
  expect(calls).toEqual([
    { ...base, method: 'GET', path },
    { ...base, method: 'POST', path: `${path}/approve`, requestBody: { kind: 'json', schema: approvalSchema, value: approval } },
    { ...base, method: 'POST', path: `${path}/cancel` }
  ]);
});

test('rejects invalid IDs, mismatched reviews and prefilled secrets', async (): Promise<void> => {
  const review = {
    ...ready, status: 'waiting_for_user', setup_id: id, connector_name: 'Catalog',
    expires_at: '2030-01-01T00:00:00Z', configuration_saved: true, settings: {},
    fields: [{ name: 'token', type: 'string', required: true, secret: true }]
  };
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json({ ...review, setup_id: 'c512de22-f875-4883-95b3-d68b6f93e7cb' }))
    .mockResolvedValueOnce(Response.json({ ...review, settings: { token: 'private' } }))
    .mockResolvedValueOnce(Response.json(review));
  const setup = new NativeSetupRoute(browserTransport({ fetch }));
  await expect(setup.get('../invalid', signal)).resolves.toEqual({ kind: 'unavailable' });
  expect(fetch).not.toHaveBeenCalled();
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unavailable' });
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unknown' });
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'review', review });
});

test.each([
  [403, 'private', 'unavailable'],
  [422, 'fresh_credentials_required', 'fresh_credentials_required'],
  [422, { code: 'fresh_credentials_required' }, 'fresh_credentials_required'],
  [503, { code: 'configuration_unavailable' }, 'check_unavailable'],
  [503, { code: 'connector_setup_write_unconfirmed' }, 'unknown'],
  [422, 'private', 'invalid'],
  [500, 'private', 'unknown']
] as const)('maps %s with %s without forwarding private data', async (status, detail, kind): Promise<void> => {
  const fetch = (): Promise<Response> => Promise.resolve(Response.json({ detail }, { status }));
  const setup = new NativeSetupRoute(browserTransport({ fetch }));
  await expect(setup.approve(id, { settings: {} }, signal)).resolves.toEqual({ kind });
});
