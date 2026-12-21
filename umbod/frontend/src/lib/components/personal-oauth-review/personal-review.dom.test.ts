import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { createFixture } from '#lib/admin/personal-mcp-servers/fixtures.test-support.js';
import { overviewFixture, setupFixture } from '#lib/admin/personal-mcp-servers/setup.test-support.js';
import { InMemoryPersonalServerDiscovery } from '#lib/admin/personal-mcp-servers/discovery.test-support.js';
import PersonalOAuthReview from './PersonalOAuthReview.svelte';
import { BrowserDecisionMarkers } from './infrastructure/decision-markers.js';
import { createPersonalReviewState } from './create-review-state.js';
import { PersonalReviewState } from './review-state.svelte.js';
import { boundReview, type Pending, type PersonalReviews } from './domain/review.js';

const reference = { setupId: '813ce24d-aa99-4669-9660-eef7bfb4a040', mechanism: 'browser_review' } as const;
const { metadata, configuration } = createFixture();
const issuer = 'https://auth.test';
const hint: Extract<Pending['personal_oauth']['metadata'], { kind: 'discovered' }> = {
  kind: 'discovered', endpoint_url: configuration.endpoint_url, issuer_url: issuer,
  scope_source: 'resource', available_scopes: ['read', 'write'], automatic_registration: 'available',
  automatic_client: { kind: 'dynamic_public' }, token_endpoint_auth_methods: ['none']
};

function replacement(): Extract<Pending, { operation: 'configure' }> {
  return {
    status: 'waiting_for_user', operation: 'configure', setup_id: reference.setupId, mechanism: reference.mechanism,
    expires_at: new Date(Date.now() + 60_000).toISOString(), connector_id: 'calendar', display_name: 'Calendar',
    endpoint_url: hint.endpoint_url, expected_revision: 'a'.repeat(64), expected_policy_revision: 'legacy', review_version: 0,
    policy: {
      connector_id: 'calendar', revision: 'legacy', requested_scopes: ['read'],
      client: { kind: 'preconfigured_public', issuer_url: issuer, client_id: 'private-id' }
    },
    personal_oauth: {
      impact: 'replacement_unpublishes_and_requires_reauthorization', prefill: { requested_scopes: [] },
      metadata: { kind: 'manual_required', reason: 'not_requested' }
    }
  };
}

function pending(): Extract<Pending, { operation: 'create' }> {
  return {
    ...metadata, endpoint_url: configuration.endpoint_url, status: 'waiting_for_user', operation: 'create',
    setup_id: reference.setupId, mechanism: reference.mechanism, expires_at: new Date(Date.now() + 60_000).toISOString(),
    connector_id: '', credential_action: 'preserve', credential_configured: false,
    authentication: { auth_type: 'oauth', authorization_mode: 'personal' },
    personal_oauth: { impact: 'new_connector', prefill: {}, metadata: hint }
  };
}

class InMemoryReviews implements PersonalReviews {
  readonly discovery = new InMemoryPersonalServerDiscovery();
  readonly inspect = vi.fn<PersonalReviews['inspect']>();
  readonly save = vi.fn<PersonalReviews['save']>().mockRejectedValue(new Error('Lost response'));
  readonly cancel = vi.fn<PersonalReviews['cancel']>();

  constructor(review: Pending) {
    this.inspect.mockResolvedValue(review);
  }
}

let component: ReturnType<typeof mount> | undefined;

async function show(state: PersonalReviewState): Promise<void> {
  if (component) await unmount(component);
  component = mount(PersonalOAuthReview, { target: document.body, props: { state, ...reference } });
  flushSync();
  await tick();
}

beforeEach((): void => {
  vi.stubGlobal('navigator', { locks: {
    request: (name: string, ...args: [LockGrantedCallback<unknown>] | [LockOptions, LockGrantedCallback<unknown>]): Promise<unknown> => {
      const grant = args.length === 1 ? args[0] : args[1];
      return Promise.resolve(grant({ name, mode: 'exclusive' }));
    }
  } });
});

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  localStorage.clear();
});

function input(selector: string): HTMLInputElement {
  const element = document.querySelector(selector);
  if (!(element instanceof HTMLInputElement)) throw new Error('Missing input: ' + selector);
  return element;
}

function button(label: string): HTMLButtonElement {
  const element = [...document.querySelectorAll('button')].find((item) => item.textContent?.includes(label));
  if (!element) throw new Error('Missing action: ' + label);
  return element;
}

function body(init?: RequestInit): unknown {
  if (typeof init?.body !== 'string') throw new Error('Missing JSON request');
  return JSON.parse(init.body);
}

async function edit(name: string, value: string): Promise<void> {
  const element = input('input[name="' + name + '"]');
  element.value = value;
  element.dispatchEvent(new Event('input', { bubbles: true }));
  await tick();
}

async function confirm(): Promise<void> {
  input('#accept-issuer').click();
  await tick();
  input('#confirm-policy').click();
  await tick();
}

test('only the referenced personal creation can open this form', (): void => {
  const valid = pending();
  const schema = boundReview(reference);
  expect(schema.safeParse({ ...valid, setup_id: crypto.randomUUID() }).success).toBe(false);
  expect(schema.safeParse({ ...valid, mechanism: 'embedded_review' }).success).toBe(false);
  expect(schema.safeParse({ ...valid, authentication: { ...valid.authentication, authorization_mode: 'shared' } }).success).toBe(false);
});

test('a policy must match the locked connector and revision', (): void => {
  const review = replacement();
  const schema = boundReview(reference);
  expect(schema.safeParse({ ...review, connector_id: 'another' }).success).toBe(false);
  expect(schema.safeParse({ ...review, expected_policy_revision: 'another' }).success).toBe(false);
});

test('replacement compares the saved policy and explicit clears, and submits only the reconfirmed settings', async (): Promise<void> => {
  const review = replacement();
  const send = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(review))
    .mockResolvedValueOnce(Response.json({ outcome: 'refresh_required', connector_id: 'calendar', saved_revision: 'r2' }));
  vi.stubGlobal('fetch', send);
  await show(createPersonalReviewState());
  await vi.waitFor(() => expect(input('input[name="scopes"]').value).toBe(''));
  expect(document.querySelector('input[name="endpoint_url"]')).toBeNull();
  expect(document.body.textContent).toContain(hint.endpoint_url);
  expect(document.body.textContent).toContain('Scopes: read');
  expect(document.body.textContent).toContain('Scopes: None');
  expect(document.body.textContent).toContain('unpublishes');
  expect(document.body.textContent).toContain('sign in again');
  const save = button('Save OAuth');
  expect(save.disabled).toBe(true);
  input('#confirm-policy').click();
  await tick();
  expect(save.disabled).toBe(false);
  await edit('scopes', 'write read');
  expect(save.disabled).toBe(true);
  input('#confirm-policy').click();
  await tick();
  save.click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Reload'));
  const path = '/api/admin/connector-proposals/' + reference.setupId;
  expect(send.mock.calls.map(([url]) => url)).toEqual([path, path + '/approve']);
  const request = send.mock.calls[1][1];
  expect(request).toMatchObject({ method: 'POST', credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'error' });
  expect(new Headers(request?.headers).has('X-Umbod-Setup-Id')).toBe(false);
  expect(body(request)).toEqual({
    review_version: 0, expected_revision: review.expected_revision, expected_policy_revision: 'legacy',
    settings: { client: review.policy.client, requested_scopes: ['read', 'write'] }, confirm_replacement: true
  });
});

test('selected issuer discovery and confirmed creation use separate private requests; a failed check stays saved', async (): Promise<void> => {
  const review = pending();
  review.personal_oauth.metadata = { kind: 'issuer_selection_required', endpoint_url: hint.endpoint_url, issuer_urls: ['https://other.test', issuer] };
  const failed = overviewFixture('failed', setupFixture({ status: 'failed', stage: 'discovery', reason: 'timeout', checked_at: new Date().toISOString() }));
  const send = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(review))
    .mockResolvedValueOnce(Response.json(hint))
    .mockResolvedValueOnce(Response.json(failed, { status: 201 }));
  vi.stubGlobal('fetch', send);
  await show(createPersonalReviewState());
  await vi.waitFor(() => expect(button('Choose an issuer').value).toBe(''));
  expect(send).toHaveBeenCalledOnce();
  button('Choose an issuer').click();
  await tick();
  const option = [...document.querySelectorAll('[role="option"]')].find((item) => item.textContent?.includes(issuer));
  if (!(option instanceof HTMLElement)) throw new Error('Missing issuer');
  option.click();
  await vi.waitFor(() => expect(input('input[name="issuer"]').value).toBe(issuer));
  expect(input('input[name="scopes"]').value).toBe('');
  await confirm();
  await edit('display_name', 'Calendar');
  expect(input('#confirm-policy').checked).toBe(false);
  await edit('scopes', 'read');
  await confirm();
  button('Save unpublished').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('check failed'));
  expect(document.querySelector('code')?.textContent).toBe(failed.connector.connector_id);
  expect(document.querySelector('form')).toBeNull();
  const path = '/api/admin/connectors/mcp/personal-oauth';
  expect(send.mock.calls.map(([url]) => url)).toEqual(['/api/admin/connector-proposals/' + reference.setupId, path + '/discovery', path]);
  for (const [, init] of send.mock.calls) {
    expect(init).toMatchObject({ credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'error' });
    expect(new Headers(init?.headers).get('X-Umbod-Web-Request')).toBe('1');
  }
  const discovery = send.mock.calls[1][1];
  expect(new Headers(discovery?.headers).has('X-Umbod-Setup-Id')).toBe(false);
  expect(body(discovery)).toEqual({ endpoint_url: hint.endpoint_url, issuer_selection: { kind: 'selected', issuer_url: issuer } });
  const save = send.mock.calls[2][1];
  expect(new Headers(save?.headers).get('X-Umbod-Setup-Id')).toBe(reference.setupId);
  expect(body(save)).toEqual({
    metadata: { ...metadata, display_name: 'Calendar' },
    configuration: { endpoint_url: hint.endpoint_url, oauth_configuration: { requested_scopes: ['read'], client: { kind: 'dynamic_public', approved_issuers: [issuer] } } }
  });
});

test('Save validates without native submission and an implicit submit cannot make a decision', async (): Promise<void> => {
  const api = new InMemoryReviews(pending());
  await show(new PersonalReviewState(api, new BrowserDecisionMarkers()));
  await vi.waitFor(() => expect(button('Save unpublished').type).toBe('button'));
  await edit('display_name', '');
  await confirm();
  const save = button('Save unpublished');
  expect(save.disabled).toBe(false);
  save.click();
  await tick();
  expect(input('#confirm-policy').checked).toBe(false);
  expect(api.save).not.toHaveBeenCalled();
  await edit('display_name', 'Calendar');
  await confirm();
  const form = save.form;
  if (!form) throw new Error('Missing review form');
  const nativeSubmit = new Event('submit', { bubbles: true, cancelable: true });
  form.dispatchEvent(nativeSubmit);
  expect(nativeSubmit.defaultPrevented).toBe(true);
  expect(api.save).not.toHaveBeenCalled();
  save.click();
  await vi.waitFor(() => expect(api.save).toHaveBeenCalledOnce());
});

test('a lost confidential save stays read-only across a pending remount and resolves only by receipt', async (): Promise<void> => {
  const review = pending();
  review.personal_oauth.prefill.client = { kind: 'preconfigured_confidential' };
  const api = new InMemoryReviews(review);
  const state = new PersonalReviewState(api, new BrowserDecisionMarkers());
  await show(state);
  await vi.waitFor(() => expect(input('input[name="clientId"]')).toBeDefined());
  await edit('clientId', 'private-id');
  await edit('clientSecret', 'private-secret');
  await confirm();
  await edit('issuer', 'https://another.test');
  expect(input('input[name="clientSecret"]').value).toBe('');
  expect(input('#accept-issuer').checked).toBe(false);
  await edit('clientId', 'new-id');
  await edit('clientSecret', 'new-secret');
  await confirm();
  const save = button('Save unpublished');
  save.click();
  save.click();
  await vi.waitFor(() => expect(button('Check status')).toBeDefined());
  expect(localStorage.length).toBe(1);
  const marker = localStorage.key(0);
  if (!marker) throw new Error('Missing pending decision');
  expect(marker.endsWith(review.setup_id)).toBe(true);
  expect(localStorage.getItem(marker)).toMatch(new RegExp('^' + Date.parse(review.expires_at) + '#[a-f0-9-]{36}:$'));
  await show(new PersonalReviewState(api, new BrowserDecisionMarkers()));
  await vi.waitFor(() => expect(button('Check status')).toBeDefined());
  expect(document.querySelector('form')).toBeNull();
  expect(document.body.innerHTML).not.toContain('new-secret');
  api.inspect.mockResolvedValueOnce({
    status: 'registered', setup_id: reference.setupId, mechanism: reference.mechanism,
    authorization_mode: 'personal', connector_id: 'calendar'
  });
  button('Check status').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('calendar'));
  expect(api.save).toHaveBeenCalledOnce();
  expect(api.cancel).not.toHaveBeenCalled();
  expect(localStorage.length).toBe(0);
});

test('an uncertain replacement rejects foreign save and receipt targets across remounts', async (): Promise<void> => {
  const review = replacement();
  review.personal_oauth.prefill = { client: { kind: 'preconfigured_public', issuer_url: 'https://other.test' } };
  const api = new InMemoryReviews(review);
  api.save.mockResolvedValueOnce({ outcome: 'refresh_required', connector_id: 'wrong', saved_revision: 'r2' });
  await show(new PersonalReviewState(api, new BrowserDecisionMarkers()));
  await vi.waitFor(() => expect(input('input[name="clientId"]').value).toBe(''));
  expect(input('input[name="scopes"]').value).toBe('read');
  await edit('clientId', 'new-id');
  vi.spyOn(api.discovery, 'discover').mockResolvedValueOnce(hint);
  button('Discover OAuth settings').click();
  await vi.waitFor(() => expect(button('Use discovered issuer')).toBeDefined());
  expect(input('input[name="issuer"]').value).toBe('https://other.test');
  expect(input('input[name="clientId"]').value).toBe('new-id');
  button('Use discovered issuer').click();
  await tick();
  expect(input('input[name="clientId"]').value).toBe('');
  await edit('clientId', 'corrected-id');
  input('#confirm-policy').click();
  await tick();
  button('Save OAuth').click();
  await vi.waitFor(() => expect(button('Check status')).toBeDefined());
  const receipt = {
    status: 'registered', setup_id: reference.setupId, mechanism: reference.mechanism,
    authorization_mode: 'personal', connector_id: 'calendar'
  } as const;
  api.inspect.mockResolvedValueOnce({ ...receipt, connector_id: 'wrong' }).mockResolvedValueOnce(receipt);
  await show(new PersonalReviewState(api, new BrowserDecisionMarkers()));
  await vi.waitFor(() => expect(button('Check status')).toBeDefined());
  expect(document.body.textContent).not.toContain('wrong');
  expect(document.querySelector('form')).toBeNull();
  button('Check status').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('calendar'));
  expect(api.save).toHaveBeenCalledOnce();
});

test('a late provider response cannot fill a changed endpoint or replace manual choices', async (): Promise<void> => {
  const api = new InMemoryReviews(pending());
  const response = Promise.withResolvers<typeof hint>();
  const discover = vi.spyOn(api.discovery, 'discover').mockReturnValueOnce(response.promise);
  await show(new PersonalReviewState(api, new BrowserDecisionMarkers()));
  await vi.waitFor(() => expect(input('input[name="issuer"]').value).toBe(issuer));
  await confirm();
  button('Discover OAuth settings').click();
  await tick();
  expect(discover).toHaveBeenCalledWith({ endpoint_url: hint.endpoint_url, issuer_selection: { kind: 'automatic' } });
  await edit('endpoint_url', 'https://other.test/mcp');
  expect(input('#confirm-policy').checked).toBe(false);
  await edit('issuer', 'https://manual.test');
  response.resolve(hint);
  await response.promise;
  await tick();
  expect(input('input[name="issuer"]').value).toBe('https://manual.test');
  expect(document.body.textContent).not.toContain(issuer);
});

test('only a definitive rejection reopens replacement, including a legacy policy without an approved issuer', async (): Promise<void> => {
  const review = replacement();
  review.policy.client = { kind: 'dynamic_public' };
  review.personal_oauth.prefill = {};
  const send = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(review))
    .mockResolvedValueOnce(Response.json({ detail: { code: 'invalid_personal_oauth_configuration' } }, { status: 422 }))
    .mockResolvedValueOnce(Response.json(review))
    .mockResolvedValueOnce(Response.json({ detail: { code: 'personal_oauth_configuration_conflict' } }, { status: 409 }))
    .mockResolvedValueOnce(Response.json(review));
  vi.stubGlobal('fetch', send);
  await show(createPersonalReviewState());
  await vi.waitFor(() => expect(input('#confirm-policy').disabled).toBe(false));
  const confirmation = input('#confirm-policy');
  expect(confirmation.closest('label')?.textContent).toContain('single issuer advertised');
  await edit('issuer', issuer);
  expect(confirmation.closest('label')?.textContent).not.toContain('single issuer advertised');
  confirmation.click();
  await tick();
  await edit('issuer', '');
  expect(confirmation.checked).toBe(false);
  expect(confirmation.closest('label')?.textContent).toContain('single issuer advertised');
  confirmation.click();
  await tick();
  button('Save OAuth').click();
  await vi.waitFor(() => expect(document.querySelector('[role="alert"]')).not.toBeNull());
  expect(body(send.mock.calls[1][1])).toMatchObject({
    settings: { client: review.policy.client, requested_scopes: review.policy.requested_scopes }
  });
  expect(button('Save OAuth').disabled).toBe(true);
  await edit('scopes', 'write');
  input('#confirm-policy').click();
  await tick();
  button('Save OAuth').click();
  await vi.waitFor(() => expect(button('Check status')).toBeDefined());
  expect(document.querySelector('form')).toBeNull();
});

test('only an exact creation conflict allows a fresh confirmation after a pending GET', async (): Promise<void> => {
  const review = pending();
  const send = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(review))
    .mockResolvedValueOnce(Response.json({ detail: { code: 'connector_conflict' } }, { status: 409 }))
    .mockResolvedValueOnce(Response.json(review))
    .mockResolvedValueOnce(Response.json({ detail: { code: 'downstream_setup_conflict' } }, { status: 409 }))
    .mockResolvedValueOnce(Response.json(review));
  vi.stubGlobal('fetch', send);
  await show(createPersonalReviewState());
  await vi.waitFor(() => expect(input('#accept-issuer').disabled).toBe(false));
  await confirm();
  button('Save unpublished').click();
  await vi.waitFor(() => expect(document.querySelector('[role="alert"]')?.textContent).toContain('path'));
  expect(send.mock.calls.map(([, request]) => request?.method)).toEqual(['GET', 'POST', 'GET']);
  expect(button('Save unpublished').disabled).toBe(true);
  await edit('public_path', '/mcp/proxies/new-path');
  await confirm();
  button('Save unpublished').click();
  await vi.waitFor(() => expect(button('Check status')).toBeDefined());
  expect(document.querySelector('form')).toBeNull();
  expect(send.mock.calls.map(([, request]) => request?.method)).toEqual(['GET', 'POST', 'GET', 'POST', 'GET']);
});

test('only the current decision owner can release a marker, and legacy decisions remain blocked', async (): Promise<void> => {
  const first = new BrowserDecisionMarkers();
  const second = new BrowserDecisionMarkers();
  const { setup_id, expires_at, connector_id } = replacement();
  const acquire = (store: BrowserDecisionMarkers): ReturnType<BrowserDecisionMarkers['begin']> =>
    store.begin(setup_id, expires_at, connector_id, new AbortController().signal);
  const [owner, blocked] = await Promise.all([acquire(first), acquire(second)]);
  if (!owner) throw new Error('Missing decision owner');
  expect(blocked).toBeUndefined();
  expect(await first.clear(setup_id, owner)).toBe(true);
  const next = await acquire(second);
  expect(next).toBeDefined();
  expect(await first.clear(setup_id, owner)).toBe(false);
  expect(second.pending(setup_id)).toEqual(next);
  const key = localStorage.key(0);
  if (!key) throw new Error('Missing marker');
  localStorage.setItem(key, String(Date.parse(expires_at)));
  expect(await acquire(first)).toBeUndefined();
});

test('closing a review during acquisition prevents submission', async (): Promise<void> => {
  const api = new InMemoryReviews(pending());
  const state = new PersonalReviewState(api, new BrowserDecisionMarkers());
  await show(state);
  await vi.waitFor(() => expect(button('Cancel setup')).toBeDefined());
  button('Cancel setup').click();
  flushSync(state.close);
  await vi.waitFor(() => expect(localStorage.length).toBe(0));
  expect(api.cancel).not.toHaveBeenCalled();
});

test('unavailable browser storage prevents a decision from leaving the review', async (): Promise<void> => {
  const api = new InMemoryReviews(pending());
  await show(new PersonalReviewState(api, new BrowserDecisionMarkers()));
  await vi.waitFor(() => expect(button('Cancel setup')).toBeDefined());
  vi.stubGlobal('localStorage', undefined);
  button('Cancel setup').click();
  await vi.waitFor(() => expect(button('Check status')).toBeDefined());
  expect(api.cancel).not.toHaveBeenCalled();
});

test('cancel has no body or setup header and a conflict reconciles the actual registration', async (): Promise<void> => {
  const send = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(pending()))
    .mockResolvedValueOnce(Response.json({}, { status: 409 }))
    .mockResolvedValueOnce(Response.json({
      status: 'registered', setup_id: reference.setupId, mechanism: reference.mechanism,
      authorization_mode: 'personal', connector_id: 'winner'
    }));
  vi.stubGlobal('fetch', send);
  await show(createPersonalReviewState());
  await vi.waitFor(() => expect(button('Cancel setup')).toBeDefined());
  button('Cancel setup').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('winner'));
  const [url, cancel] = send.mock.calls[1];
  expect(url).toBe('/api/admin/connector-proposals/' + reference.setupId + '/cancel');
  expect(cancel?.method).toBe('POST');
  expect(cancel?.body).toBeUndefined();
  expect(new Headers(cancel?.headers).has('Content-Type')).toBe(false);
  expect(new Headers(cancel?.headers).has('X-Umbod-Setup-Id')).toBe(false);
  expect(document.querySelector('button')).toBeNull();
});
