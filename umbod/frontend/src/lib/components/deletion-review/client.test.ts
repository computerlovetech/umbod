import { expect, it, vi } from 'vitest';
import { decisionSchema, prepareSchema } from './domain/review.js';
import { ReviewApi } from './infrastructure/client.js';
import { PrivateTransport, ReviewRequestError, SchemaValidationError } from './infrastructure/private-transport.js';
import type { RequestContract, Transport } from './infrastructure/transport.js';
import { completed, pending, reference } from './review.test-support.js';

const connector = { connector_kind: 'downstream_mcp', connector_id: 'calendar' } as const;
const path = `/api/admin/connector-deletion-reviews/${reference.interactionId}`;

it('binds review routes and normalizes a nullable receipt', async () => {
  const calls: RequestContract<unknown>[] = [];
  const transport: Transport = {
    request<T>(contract: RequestContract<T>): Promise<T> {
      calls.push(contract);
      return contract.outputSchema.parseAsync({ ...pending(), receipt: null });
    }
  };
  const { reviews } = new ReviewApi(transport);
  const { signal } = new AbortController();
  expect((await reviews.prepare(connector, signal)).receipt).toBeUndefined();
  expect((await reviews.inspect(reference, signal)).receipt).toBeUndefined();
  await reviews.decide(reference, 'cancel', signal);
  expect(calls).toMatchObject([
    { method: 'POST', path: '/api/admin/connector-deletion-reviews', signal, body: connector, inputSchema: prepareSchema },
    { method: 'GET', path, signal },
    { method: 'POST', path: `${path}/decision`, body: { decision: 'cancel' }, signal,
      inputSchema: decisionSchema }
  ]);
});

it('rejects unsafe ids and malformed decisions before sending', async () => {
  const send = vi.fn<typeof fetch>();
  const transport = new PrivateTransport(send);
  const { reviews } = new ReviewApi(transport);
  const { signal } = new AbortController();
  await expect(reviews.prepare({ connector_kind: 'portable', connector_id: reference.interactionId }, signal))
    .rejects.toMatchObject({ direction: 'outbound' });
  await expect(reviews.prepare({ connector_kind: 'downstream_mcp', connector_id: 'PORTABLE:foo' }, signal))
    .rejects.toMatchObject({ direction: 'outbound' });
  await expect(reviews.inspect({ ...reference, interactionId: '../x' }, signal)).rejects.toMatchObject({ direction: 'outbound' });
  await expect(transport.request({
    method: 'POST', path, body: { decision: 'yes' }, signal,
    inputSchema: decisionSchema, outputSchema: decisionSchema
  })).rejects.toMatchObject({ direction: 'outbound' });
  expect(send).not.toHaveBeenCalled();
});

it.each([
  { operation: 'create_connector' },
  { interaction_id: 'cf446627-26d7-4149-b56b-15ebbbed3f50' },
  { mechanism: 'embedded_review' },
  { mechanism: 'form_confirmation' },
  { consequences: [] },
  { mutation: 'unknown' },
  { status: 'completed', mutation: 'completed' },
  { ...completed(), target: { ...pending().target, connector_id: 'other' } }
])('rejects an invalid or mismatched review %j', async (changes) => {
  const { reviews } = new ReviewApi(new PrivateTransport(() => Promise.resolve(Response.json({ ...pending(), ...changes }))));
  await expect(reviews.inspect(reference, new AbortController().signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

it.each([
  { mechanism: 'embedded_review' },
  { target: { ...pending().target, connector_id: 'other' } },
  { extra: true },
  completed()
])('rejects invalid workspace preparation %#', async (changes): Promise<void> => {
  const { reviews } = new ReviewApi(new PrivateTransport(() => Promise.resolve(Response.json({ ...pending(), ...changes }))));
  await expect(reviews.prepare(connector, new AbortController().signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

it('maps access failures without disclosing response bodies', async () => {
  const { reviews } = new ReviewApi(new PrivateTransport(() => Promise.resolve(new Response('private', { status: 403 }))));
  await expect(reviews.inspect(reference, new AbortController().signal)).rejects.toEqual(new ReviewRequestError(403));
});
