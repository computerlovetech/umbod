import { expect, test, vi } from 'vitest';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration.js';
import { browserTransport } from '../infrastructure/transport.js';
import { SdkSetupRoute } from './sdk-setup-route.js';

const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
const url = `/api/admin/connector-proposals/${id}`;
const ready = { status: 'ready', published: true, connector_id: 'cf32c49b-75ad-4109-a3d5-f13eff60b20e' };
const revisionId = 'c0d0a659-977a-4b54-86a6-0399e2c32d98';
const signal = new AbortController().signal;

function adapter(fetch: typeof globalThis.fetch): SdkSetupRoute {
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: 'https://api.example.test/api', mcpBaseUrl: '/mcp' });
  return new SdkSetupRoute(browserTransport({ configuration, fetch }));
}

test.each([
  ['connector_setup_unavailable', 'check_unavailable'],
  ['connector_setup_write_unconfirmed', 'unknown']
])('distinguishes %s during approval', async (code, kind): Promise<void> => {
  const setup = adapter(() => Promise.resolve(Response.json({ detail: { code, message: 'private' } }, { status: 503 })));
  await expect(setup.approve(id, { configuration: {}, http_targets: {} }, signal)).resolves.toEqual({ kind });
});

test('reads and writes only the protected same-origin setup resource without caching or disclosing the setup path in referrers', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>(() => Promise.resolve(Response.json(ready)));
  const setup = adapter(fetch);
  const listings = { origin: 'https://LISTINGS.example/', authentication_type: 'bearer', bearer_token: 'fresh-bearer-token' } as const;
  const approval = { configuration: {}, http_targets: { listings } };

  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'review', review: ready });
  await expect(setup.approve(id, approval, signal)).resolves.toEqual({ kind: 'review', review: ready });
  await expect(setup.cancel(id, signal)).resolves.toEqual({ kind: 'review', review: ready });

  const base = {
    signal, mode: 'same-origin', cache: 'no-store', credentials: 'same-origin', referrerPolicy: 'strict-origin', redirect: 'error',
    headers: { 'X-Umbod-Web-Request': '1' }
  };
  expect(fetch.mock.calls).toEqual([
    [url, { ...base, method: 'GET' }],
    [`${url}/approve`, {
      ...base, method: 'POST', headers: { ...base.headers, 'content-type': 'application/json' },
      body: JSON.stringify({ configuration: {}, http_targets: { listings: { ...listings, origin: 'https://listings.example' } } })
    }],
    [`${url}/cancel`, { ...base, method: 'POST' }]
  ]);

  await expect(setup.approve(id, { configuration: {}, http_targets: { listings: { ...listings, origin: 'https://listings.example/path' } } }, signal)).resolves.toEqual({ kind: 'unknown' });
  expect(fetch).toHaveBeenCalledTimes(3);
});

test('publishes the reviewed revision only on a separate protected POST confirmed by a 204', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(new Response(null, { status: 204 }));
  const setup = adapter(fetch);

  await expect(setup.publish(id, ready.connector_id, revisionId, signal)).resolves.toBe('published');
  expect(fetch.mock.calls).toEqual([[`/api/admin/connectors/sdk/setup/${id}/publish`, {
    method: 'POST', signal, mode: 'same-origin', cache: 'no-store', credentials: 'same-origin', referrerPolicy: 'strict-origin', redirect: 'error',
    headers: { 'X-Umbod-Web-Request': '1', 'content-type': 'application/json' },
    body: JSON.stringify({ connector_id: ready.connector_id, active_revision_id: revisionId })
  }]]);
});

test.each([401, 403, 404, 409, 422])('reports publication rejection for HTTP %s', async (status): Promise<void> => {
  const setup = adapter(() => Promise.resolve(new Response(null, { status })));
  await expect(setup.publish(id, ready.connector_id, revisionId, signal)).resolves.toBe('rejected');
});

test('never infers publication from an unexpected response or transport failure', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json(ready))
    .mockResolvedValueOnce(new Response(null, { status: 202 }))
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockRejectedValueOnce(new TypeError('disconnected'));
  const setup = adapter(fetch);
  for (let attempt = 0; attempt < 4; attempt++) {
    await expect(setup.publish(id, ready.connector_id, revisionId, signal)).resolves.toBe('unknown');
  }
  expect(fetch).toHaveBeenCalledTimes(4);
});

test('rejects invalid proposal IDs before sending a request', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>();
  const setup = adapter(fetch);
  await expect(setup.get('..', signal)).resolves.toEqual({ kind: 'unavailable' });
  await expect(setup.approve('..', { configuration: {}, http_targets: {} }, signal)).resolves.toEqual({ kind: 'unavailable' });
  await expect(setup.cancel('..', signal)).resolves.toEqual({ kind: 'unavailable' });
  expect(fetch).not.toHaveBeenCalled();
});

test('rejects invalid publication identifiers before sending a request', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>();
  const setup = adapter(fetch);
  await expect(setup.publish('..', ready.connector_id, revisionId, signal)).resolves.toBe('rejected');
  await expect(setup.publish(id, '', revisionId, signal)).resolves.toBe('rejected');
  await expect(setup.publish(id, ready.connector_id, '', signal)).resolves.toBe('rejected');
  expect(fetch).not.toHaveBeenCalled();
});

test.each([401, 403, 404])('maps %s to the same unavailable result without exposing the body', async (status): Promise<void> => {
  const setup = adapter(() => Promise.resolve(Response.json({ detail: 'protected information' }, { status })));
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unavailable' });
});

test('rejects a receipt without publication state', async (): Promise<void> => {
  const setup = adapter(() => Promise.resolve(Response.json({ ...ready, published: undefined })));
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unknown' });
});

test('requires field metadata and suggestions on pending reviews and sends exact nonsecret values', async (): Promise<void> => {
  const review = {
    status: 'waiting_for_user', published: true, connector_id: ready.connector_id, connector_name: 'Listings', active_revision_id: id,
    http_targets: [],
    expires_at: '2030-01-01T00:00:00Z'
  } as const;
  const waiting = {
    ...review, configuration_fields: [
      { name: 'site', label: 'Site', type: 'string', required: true, min_length: 1, max_length: 10, choices: [] },
      { name: 'count', label: 'Count', type: 'integer', required: true, minimum: 0, maximum: 2, choices: [] },
      { name: 'hide', label: 'Hide', type: 'boolean', required: false, choices: [false, true] },
      { name: 'ratio', label: 'Ratio', type: 'number', required: true, choices: [0.25, 1] }
    ],
    configuration: { site: ' old ', count: 0, hide: false }
  };
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json(review))
    .mockResolvedValueOnce(Response.json({ ...waiting, configuration: { site: 2 } }))
    .mockResolvedValueOnce(Response.json(waiting))
    .mockResolvedValueOnce(Response.json(ready));
  const setup = adapter(fetch);
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unknown' });
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unknown' });
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'review', review: waiting });
  const approval = { configuration: { site: ' new ', count: 0, hide: false, ratio: 0.25 }, http_targets: {} };
  await expect(setup.approve(id, approval, signal)).resolves.toEqual({ kind: 'review', review: ready });
  expect(fetch.mock.calls.at(-1)?.[1]?.body).toBe(JSON.stringify(approval));
});

test.each([
  { name: 'token' }, { label: 'API Key' }, { type: 'string' }, { minimum: 3 }, { minimum: 0.5 },
  { choices: [true] }, { choices: [0, 0] }, { choices: [0, 3] }, { min_length: 1 }, { writeOnly: false }
])('rejects unsafe or inconsistent settings metadata: %j', async (invalid): Promise<void> => {
  const field = { name: 'count', label: 'Count', type: 'integer', required: false, choices: [], minimum: 0, maximum: 2 };
  const proposal = {
    status: 'waiting_for_user', published: false, connector_id: ready.connector_id, connector_name: 'Listings', active_revision_id: id,
    http_targets: [], configuration_fields: [{ ...field, ...invalid }], configuration: {}, expires_at: '2030-01-01T00:00:00Z'
  };
  const setup = adapter(() => Promise.resolve(Response.json(proposal)));
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unknown' });
});

test('accepts distinct review targets up to the limit and rejects credentials in a proposal', async (): Promise<void> => {
  const target = { target_id: 'listings', description: 'Get listings', origin: 'https://listings.example', token_headers: {}, authentication_type: 'bearer', action: 'replace' };
  const mapped = { ...target, authentication_type: 'header_token', token_headers: { default: 'X-Api-Key' } };
  const targets = [mapped, ...Array.from({ length: 15 }, (_, index) => ({ ...target, target_id: `listings_${index}` }))];
  const review = {
    status: 'waiting_for_user', published: true, connector_id: ready.connector_id, connector_name: 'Listings', active_revision_id: id,
    http_targets: targets, configuration_fields: [], configuration: {}, expires_at: '2030-01-01T00:00:00Z'
  };
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json(review))
    .mockResolvedValueOnce(Response.json({ ...review, http_targets: [...targets, { ...target, target_id: 'extra' }] }))
    .mockResolvedValueOnce(Response.json({ ...review, http_targets: [target, target] }))
    .mockResolvedValueOnce(Response.json({ ...review, http_targets: [{ ...mapped, header_tokens: { default: 'private' } }] }))
    .mockResolvedValueOnce(Response.json({ ...review, http_targets: [{ ...target, bearer_token: 'private' }] }));
  const setup = adapter(fetch);
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'review', review });
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unknown' });
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unknown' });
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unknown' });
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unknown' });
});

test('recognizes a failed configuration check without exposing connector-authored values', async (): Promise<void> => {
  const setup = adapter(() => Promise.resolve(Response.json({
    detail: [{ loc: ['body', 'configuration'], msg: 'private' }]
  }, { status: 422 })));
  await expect(setup.approve(id, { configuration: {}, http_targets: {} }, signal))
    .resolves.toEqual({ kind: 'invalid', fields: [['body', 'configuration']] });
});

test('exposes only recognized field identifiers for validation errors', async (): Promise<void> => {
  const setup = adapter(() => Promise.resolve(Response.json({ detail: [
    { loc: ['body', 'configuration'] },
    { loc: ['body', 'http_targets', 'listings', 'bearer_token'], input: 'secret-echo', msg: 'secret-echo' },
    { loc: ['body', 'http_targets', 'archive', 'header_tokens', 'default'], input: 'secret-echo', msg: 'secret-echo' },
    { loc: ['body', 'secret-echo'], input: 'secret-echo' }
  ] }, { status: 422 })));
  await expect(setup.cancel(id, signal)).resolves.toEqual({ kind: 'invalid', fields: [
    ['body', 'configuration'], ['body', 'http_targets', 'listings', 'bearer_token'], ['body', 'http_targets', 'archive', 'header_tokens', 'default']
  ] });
});

test.each([Response.json({ ...ready, connector_id: 'https://foreign.example' }), Response.json({ ...ready, bearer_token: 'secret-echo' }), Response.json({ detail: 'private' }, { status: 503 })])(
  'treats a malformed or unknown outcome as unconfirmed', async (response): Promise<void> => {
    await expect(adapter(() => Promise.resolve(response)).get(id, signal)).resolves.toEqual({ kind: 'unknown' });
  }
);
