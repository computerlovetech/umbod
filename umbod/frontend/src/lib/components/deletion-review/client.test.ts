import { expect, it, vi } from 'vitest';
import { HttpTransport, SchemaValidationError, type TransportRequest } from '#lib/admin/infrastructure/http-transport.js';
import { decisionSchema, prepareSchema } from './domain/review.js';
import { ReviewApi, ReviewRequestError } from './infrastructure/client.js';
import { completed, groupReview, namespaceReview, pending, reference } from './review.test-support.js';

const connector = { connector_kind: 'downstream_mcp', connector_id: 'calendar' } as const;
const root = '/admin/connector-deletion-reviews';
const path = `${root}/${reference.interactionId}`;

function respondingWith(body: unknown, status: number = 200): ReviewApi {
  return new ReviewApi(new HttpTransport({ fetch: (): Promise<Response> => Promise.resolve(Response.json(body, { status })) }));
}

it('binds private review routes and normalizes a nullable receipt', async (): Promise<void> => {
  const calls: TransportRequest<unknown>[] = [];
  const reviews = new ReviewApi({
    request<T>(contract: TransportRequest<T>): Promise<T> {
      calls.push(contract);
      if (!contract.outputSchema) throw new Error('Missing review schema');
      return contract.outputSchema.parseAsync({ ...pending(), receipt: null });
    }
  });
  const controller = new AbortController();
  expect((await reviews.prepare(connector, controller.signal)).receipt).toBeUndefined();
  await reviews.inspect(reference, controller.signal);
  await reviews.decide(reference, 'cancel', controller.signal);
  const privacy = { privateSameOrigin: true, expectedStatus: 200 };
  expect(calls).toMatchObject([
    { ...privacy, method: 'POST', path: root, requestBody: { kind: 'json', value: connector, schema: prepareSchema } },
    { ...privacy, method: 'GET', path },
    { ...privacy, method: 'POST', path: `${path}/decision`, requestBody: { kind: 'json', value: { decision: 'cancel' }, schema: decisionSchema } }
  ]);
  controller.abort();
  expect(calls.every(({ signal }) => signal?.aborted)).toBe(true);
});

it('requires the selected group revision and an exact completion receipt', async (): Promise<void> => {
  const request = { operation: 'delete_group', group_id: ' /../ ', expected_revision: 3 } as const;
  const review = groupReview(request.group_id, 'Operators', 4);
  const { signal } = new AbortController();
  await expect(respondingWith(review).prepare(request, signal)).rejects.toBeInstanceOf(SchemaValidationError);
  const wrongReceipt = {
    ...review, status: 'completed', mutation: 'completed', next_action: 'none',
    receipt: { group_id: '/../', deleted: true }
  };
  await expect(respondingWith(wrongReceipt).decide({ ...reference, operation: request.operation }, 'approve', signal))
    .rejects.toBeInstanceOf(SchemaValidationError);
});

it('binds both saved namespace revisions and the completed receipt to the selected UUID', async (): Promise<void> => {
  const request = { operation: 'delete_namespace', namespace_id: crypto.randomUUID(), expected_revision: 2, expected_root_revision: 3 } as const;
  const { signal } = new AbortController();
  for (const [policy, root] of [[1, 3], [2, 4]]) {
    const changed = namespaceReview(request.namespace_id, 'Research', policy, root);
    await expect(respondingWith(changed).prepare(request, signal)).rejects.toBeInstanceOf(SchemaValidationError);
  }
  const wrongReceipt = {
    ...namespaceReview(request.namespace_id, 'Research', 2, 3), status: 'completed', mutation: 'completed', next_action: 'none',
    receipt: { namespace_id: crypto.randomUUID(), deleted: true }
  };
  await expect(respondingWith(wrongReceipt).decide({ ...reference, operation: request.operation }, 'approve', signal))
    .rejects.toBeInstanceOf(SchemaValidationError);
});

it('accepts a group rejection only on a stale review', async (): Promise<void> => {
  const review = { ...groupReview('team', 'Operators', 3), rejection: 'group_mapped' };
  const group = { ...reference, operation: review.operation };
  const { signal } = new AbortController();
  await expect(respondingWith(review).inspect(group, signal)).rejects.toBeInstanceOf(SchemaValidationError);
  const stale = { ...review, status: 'stale', next_action: 'new_request' };
  await expect(respondingWith(stale).inspect(group, signal)).resolves.toEqual(stale);
});

it('rejects unsafe ids before sending', async (): Promise<void> => {
  const send = vi.fn<typeof fetch>();
  const reviews = new ReviewApi(new HttpTransport({ fetch: send }));
  const { signal } = new AbortController();
  await expect(reviews.prepare({ connector_kind: 'portable', connector_id: reference.interactionId }, signal))
    .rejects.toMatchObject({ direction: 'outbound' });
  await expect(reviews.prepare({ connector_kind: 'downstream_mcp', connector_id: 'PORTABLE:foo' }, signal))
    .rejects.toMatchObject({ direction: 'outbound' });
  await expect(reviews.inspect({ ...reference, interactionId: '../x' }, signal)).rejects.toMatchObject({ direction: 'outbound' });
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
])('rejects an invalid or mismatched review %j', async (changes): Promise<void> => {
  const reviews = respondingWith({ ...pending(), ...changes });
  await expect(reviews.inspect(reference, new AbortController().signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

it.each([
  { mechanism: 'embedded_review' },
  { target: { ...pending().target, connector_id: 'other' } },
  { extra: true },
  completed()
])('rejects invalid workspace preparation %#', async (changes): Promise<void> => {
  const reviews = respondingWith({ ...pending(), ...changes });
  await expect(reviews.prepare(connector, new AbortController().signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

it.each([
  { status: 201, body: pending(), code: undefined },
  { status: 403, body: { detail: { code: 'connector_changed' } }, code: undefined },
  { status: 409, body: { detail: { code: 'connector_changed', extra: 'private' } }, code: undefined },
  { status: 409, body: { detail: { code: 'connector_has_grants' } }, code: 'connector_has_grants' },
  { status: 409, body: { detail: { code: 'connector_changed' } }, code: 'connector_changed' }
])('only exposes validated conflict codes on failure %#', async ({ status, body, code }): Promise<void> => {
  const failure = respondingWith(body, status).prepare(connector, new AbortController().signal);
  await expect(failure).rejects.toBeInstanceOf(ReviewRequestError);
  await expect(failure).rejects.toMatchObject({ code, message: 'Review request failed' });
  await expect(failure).rejects.not.toHaveProperty('body');
});
