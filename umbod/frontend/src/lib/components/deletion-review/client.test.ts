import { expect, it, vi } from 'vitest';
import { HttpTransport, SchemaValidationError, type TransportRequest } from '#lib/admin/infrastructure/http-transport.js';
import { bindingBatchReviewSchema, matchesBindingBatch } from './domain/binding-batch.js';
import { decisionSchema, prepareSchema } from './domain/review.js';
import { ReviewApi, ReviewRequestError } from './infrastructure/client.js';
import { completed, groupReview, namespaceReview, pending, reference, sourceReview } from './review.test-support.js';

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
  expect(await reviews.prepare(connector, controller.signal)).toMatchObject({ receipt: undefined });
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

it('pins ordered mapping pairs and distinguishes unchanged defaults from reset receipts', async (): Promise<void> => {
  const mappings = ['Team', ' Team '].map((external_value) => ({ external_value, group_id: 'ops' }));
  const target = { source: 'admin_override' as const, revision: 'a'.repeat(64), mappings };
  const operation = 'reset_provider_group_mappings';
  const review = { ...pending(), operation, target, receipt: null };
  const { signal } = new AbortController();
  const defaults = { source: 'built_in_default', revision: '26b32c57f25fc6fa8254313a10b28e788c23e9377f03ea62c0252c608faefa74', mappings: [] };
  await expect(respondingWith(defaults).prepare(target, signal)).resolves.toEqual(defaults);
  await expect(respondingWith(review).prepare({ ...target, mappings: [...mappings].reverse() }, signal))
    .rejects.toBeInstanceOf(SchemaValidationError);
  const completed = { ...review, status: 'completed', mutation: 'completed', next_action: 'none' };
  for (const response of [defaults, { ...completed, receipt: { ...defaults, revision: target.revision } }]) {
    await expect(respondingWith(response).decide({ ...reference, operation }, 'approve', signal))
      .rejects.toBeInstanceOf(SchemaValidationError);
  }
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

it('requires the selected skill source version and an exact source receipt', async (): Promise<void> => {
  const review = sourceReview(crypto.randomUUID(), 'Team');
  const { operation, target: { source_id } } = review;
  const { signal } = new AbortController();
  await expect(respondingWith(review).prepare({ operation, source_id, expected_configuration_version: 2 }, signal))
    .rejects.toBeInstanceOf(SchemaValidationError);
  const completed = {
    ...review, status: 'completed', mutation: 'completed', next_action: 'none',
    receipt: { source_id: crypto.randomUUID(), deleted: true }
  };
  await expect(respondingWith(completed).decide({ ...reference, operation }, 'approve', signal))
    .rejects.toBeInstanceOf(SchemaValidationError);
});

it('requires a receipt for the exact HTTP binding, not another target on the connector', async (): Promise<void> => {
  const connector = { connector_kind: 'sdk', connector_id: `sdk:${crypto.randomUUID()}` };
  const target = { kind: 'http', target_id: 'reports' };
  const review = {
    ...completed(), operation: 'delete_sdk_target_binding',
    target: { connector, target, active_revision_id: crypto.randomUUID(), binding_version: crypto.randomUUID() },
    receipt: { connector, target, deleted: true }
  };
  const inspection = { ...reference, operation: undefined };
  const { signal } = new AbortController();
  await expect(respondingWith(review).inspect(inspection, signal)).resolves.toEqual(review);
  const receipt = { ...review.receipt, target: { ...target, target_id: 'other' } };
  await expect(respondingWith({ ...review, receipt }).inspect(inspection, signal)).rejects.toBeInstanceOf(SchemaValidationError);
});

it('binds a workspace-only receipt to sorted, disjoint edits and distinguishes empty settings from omission', async (): Promise<void> => {
  const target = {
    connector_id: crypto.randomUUID(), active_revision_id: crypto.randomUUID(),
    removed: ['a', 'b'], updated: ['c'], settings: 'replace'
  };
  const review = bindingBatchReviewSchema.parse({
    ...completed(), operation: 'save_sdk_bindings', target, receipt: { ...target, saved: true }
  });
  const changes = {
    expected_revision: 'f'.repeat(64), expected_active_revision_id: target.active_revision_id,
    expected_http_versions: { a: crypto.randomUUID(), b: crypto.randomUUID() },
    http_targets: { b: null, a: null, c: { origin: 'https://example.org', authentication_type: 'none' } }
  } as const;
  expect(matchesBindingBatch(review, target.connector_id, changes)).toBe(false);
  expect(matchesBindingBatch(review, target.connector_id, { ...changes, configuration: {} })).toBe(true);
  for (const removed of [['b', 'a'], ['a', 'a'], ['a', 'c']]) {
    const changed = { ...target, removed };
    expect(bindingBatchReviewSchema.safeParse({ ...review, target: changed, receipt: { ...changed, saved: true } }).success).toBe(false);
  }
  const empty = { ...target, removed: [], updated: [], settings: 'unchanged' };
  expect(bindingBatchReviewSchema.safeParse({ ...review, target: empty, receipt: { ...empty, saved: true } }).success).toBe(false);
  expect(bindingBatchReviewSchema.safeParse({ ...review, target: { ...target, updated: [] } }).success).toBe(false);
  await expect(respondingWith(review).inspect({ ...reference, operation: undefined }, new AbortController().signal))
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
  await expect(reviews.prepare({ connector_kind: 'sdk', connector_id: reference.interactionId }, signal))
    .rejects.toMatchObject({ direction: 'outbound' });
  await expect(reviews.prepare({ connector_kind: 'downstream_mcp', connector_id: 'SDK:foo' }, signal))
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
