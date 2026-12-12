import { expect, test, vi } from 'vitest';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration.js';
import { browserTransport } from '../infrastructure/transport.js';
import { HttpSetupRoute } from './http-setup-route.js';

const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
const url = `/api/admin/connectors/portable/http-setup/${id}`;
const ready = { status: 'ready', connector_id: 'cf32c49b-75ad-4109-a3d5-f13eff60b20e' };
const signal = new AbortController().signal;

function adapter(fetch: typeof globalThis.fetch): HttpSetupRoute {
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  return new HttpSetupRoute(browserTransport({ configuration, fetch }));
}

test('reads and writes only the protected same-origin setup resource without caching or disclosing the setup path in referrers', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>(() => Promise.resolve(Response.json(ready)));
  const setup = adapter(fetch);
  const approval = { origin: 'https://LISTINGS.example/', authentication_type: 'bearer', bearer_token: 'fresh-bearer-token' } as const;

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
      body: JSON.stringify({ ...approval, origin: 'https://listings.example' })
    }],
    [`${url}/cancel`, { ...base, method: 'POST' }]
  ]);

  await expect(setup.approve(id, { ...approval, origin: 'https://listings.example/path' }, signal)).resolves.toEqual({ kind: 'unknown' });
  expect(fetch).toHaveBeenCalledTimes(3);
});

test.each([401, 403, 404])('maps %s to the same unavailable result without exposing the body', async (status): Promise<void> => {
  const setup = adapter(() => Promise.resolve(Response.json({ detail: 'protected information' }, { status })));
  await expect(setup.get(id, signal)).resolves.toEqual({ kind: 'unavailable' });
});

test('recognizes a failed default check without exposing connector-authored values', async (): Promise<void> => {
  const setup = adapter(() => Promise.resolve(Response.json({
    detail: { code: 'configuration_check_failed', message: 'private' }
  }, { status: 422 })));
  await expect(setup.approve(id, { origin: 'https://listings.example', authentication_type: 'none' }, signal))
    .resolves.toEqual({ kind: 'configuration_failed' });
});

test('exposes only recognized field identifiers for validation errors', async (): Promise<void> => {
  const setup = adapter(() => Promise.resolve(Response.json({ detail: [
    { loc: ['body', 'bearer_token'], input: 'secret-echo', msg: 'secret-echo' },
    { loc: ['body', 'secret-echo'], input: 'secret-echo' }
  ] }, { status: 422 })));
  await expect(setup.cancel(id, signal)).resolves.toEqual({ kind: 'invalid', fields: ['bearer_token'] });
});

test.each([Response.json({ ...ready, connector_id: 'https://foreign.example' }), Response.json({ ...ready, bearer_token: 'secret-echo' }), Response.json({ detail: 'private' }, { status: 503 })])(
  'treats a malformed or unknown outcome as unconfirmed', async (response): Promise<void> => {
    await expect(adapter(() => Promise.resolve(response)).get(id, signal)).resolves.toEqual({ kind: 'unknown' });
  }
);
