import { HttpSetupDraft } from './http-setup-draft.js';
import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import type { SdkSetupReview } from '#lib/admin/sdk-connectors/domain/sdk-setup.js';
import type { SdkSetup, SdkSetupResult } from '#lib/admin/sdk-connectors/sdk-setup-port.js';
import ConnectorSetupPage from './ConnectorSetupPage.svelte';
import { SdkSetupState } from './sdk-setup-state.svelte.js';

const id = 'c512de22-f875-4883-95b3-d68b6f93e7cb';
const connectorId = 'cf32c49b-75ad-4109-a3d5-f13eff60b20e';
const revisionId = 'd1a42d53-b1c6-40ea-b2c9-22fa31fe6fcf';
const publish = vi.fn<SdkSetup['publish']>();
const openConnector = vi.fn<(connectorId: string) => void>();
const ready = { status: 'ready', published: false, connector_id: connectorId } as const;
const origin = 'https://listings.example';
const corrected = 'https://new-listings.example';
const secret = 'unique-test-bearer';
let rendered: ReturnType<typeof mount> | undefined;

type Suggestions = Partial<Pick<Extract<SdkSetupReview, { status: 'waiting_for_user' }>, 'published' | 'configuration_fields' | 'configuration' | 'http_targets'>>;

function waiting(authenticationType: 'none' | 'bearer' = 'bearer', milliseconds = 60_000,
  suggestions: Suggestions = {}): SdkSetupResult {
  return { kind: 'review', review: {
    status: 'waiting_for_user', published: false, connector_id: connectorId, connector_name: 'Listings <b>catalogue</b>',
    active_revision_id: revisionId,
    http_targets: [{ target_id: 'listings', description: '<img src="local"> Get listings', origin, token_headers: {}, authentication_type: authenticationType, action: 'configure' }],
    configuration_fields: [], configuration: {}, ...suggestions, expires_at: new Date(Date.now() + milliseconds).toISOString()
  } };
}

function outcome(review: SdkSetupReview): SdkSetupResult { return { kind: 'review', review }; }

function show(overrides: Partial<SdkSetup>, setupId: string | null = id): void {
  const unexpected = (): never => { throw new Error('Unexpected request'); };
  const api: SdkSetup = { get: unexpected, approve: unexpected, cancel: unexpected, publish, ...overrides };
  rendered = mount(ConnectorSetupPage, {
    target: document.body,
    props: { state: new SdkSetupState(setupId ?? undefined, api, openConnector) }
  });
}

function control<T extends Element>(selector: string): T {
  const result = document.querySelector<T>(selector);
  if (!result) throw new Error(`Missing ${selector}`);
  return result;
}

function button(label: string): HTMLButtonElement {
  const result = Array.from(document.querySelectorAll('button')).find((candidate) => candidate.textContent.trim() === label);
  if (!result) throw new Error(`Missing button: ${label}`);
  return result;
}

async function change(selector: string, value: string): Promise<void> {
  const field = control<HTMLInputElement>(selector);
  field.value = value;
  field.dispatchEvent(new Event('input', { bubbles: true }));
  await tick();
}

async function choose(label: string, selector = '[role="combobox"]'): Promise<void> {
  control<HTMLButtonElement>(selector).click();
  await tick();
  const option = Array.from(document.querySelectorAll<HTMLElement>('[role="option"]')).find((candidate) => candidate.textContent.trim() === label);
  if (!option) throw new Error(`Missing option: ${label}`);
  option.click();
  await tick();
}

function submit(form = control('form')): void {
  form.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
}

async function shows(copy: string): Promise<void> {
  await vi.waitFor(() => expect(document.body.textContent).toContain(copy));
}

afterEach(async (): Promise<void> => {
  if (rendered) await unmount(rendered);
  rendered = undefined;
  openConnector.mockClear();
  publish.mockReset();
  document.body.replaceChildren();
  vi.useRealTimers();
});

test('authorizes before displaying review, treats authored content as text and saves no-auth only after approval', async (): Promise<void> => {
  const access = Promise.withResolvers<SdkSetupResult>();
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue(outcome(ready));
  show({ get: () => access.promise, approve });
  expect(document.body.textContent).toContain('Loading connector setup');
  expect(document.querySelector('form')).toBeNull();
  access.resolve(waiting('none'));
  await shows('Listings <b>catalogue</b>');
  expect(document.querySelector('.proposal img, b, input[type="password"]')).toBeNull();
  const details = control<HTMLDetailsElement>('details');
  expect(details.open).toBe(false);
  expect(details.querySelector('summary')?.textContent).toBe('Connector details');
  expect(details.textContent).toContain('d1a42d53-b1c6-40ea-b2c9-22fa31fe6fcf');
  expect(document.body.textContent).toContain('Agent proposal · service not verified');
  expect(document.body.textContent).toContain('<img src="local"> Get listings');
  expect(control<HTMLInputElement>('input[type="url"]').value).toBe(origin);
  expect(approve).not.toHaveBeenCalled();

  button('Save connection').click();
  await shows('Publish connector');
  expect(publish).not.toHaveBeenCalled();
  expect(openConnector).not.toHaveBeenCalled();
  button('Finish without publishing').click();
  await shows('Opening connector');
  expect(publish).not.toHaveBeenCalled();
  expect(openConnector).toHaveBeenCalledExactlyOnceWith(connectorId);
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, { configuration: {}, http_targets: { listings: { origin, authentication_type: 'none' } } }, expect.any(AbortSignal));
  expect(document.body.textContent).not.toContain('Connection saved');
  expect(document.querySelector('form')).toBeNull();
});

test('live configuration approval returns directly to the connector', async (): Promise<void> => {
  show({
    get: () => Promise.resolve(waiting('none', 60000, { published: true })),
    approve: () => Promise.resolve(outcome({ ...ready, published: true }))
  });
  await shows('stay published');
  button('Save connection').click();
  await shows('Opening connector');
  expect(document.body.textContent).not.toContain('Publish connector');
  expect(publish).not.toHaveBeenCalled();
  expect(openConnector).toHaveBeenCalledExactlyOnceWith(connectorId);
});

test('reviews settings alone and preserves corrections across configuration errors', async (): Promise<void> => {
  const review = waiting('none', 60_000, {
    http_targets: [],
    configuration_fields: [{ name: 'site', label: 'Site', type: 'string', required: true, min_length: 1, max_length: 10, choices: [] }],
    configuration: { site: 'saved' }
  });
  const approve = vi.fn<SdkSetup['approve']>()
    .mockResolvedValueOnce({ kind: 'invalid', fields: [['body', 'configuration']] })
    .mockResolvedValueOnce(outcome({ status: 'needs_attention', reason: 'configuration_changed' }));
  show({ get: () => Promise.resolve(review), approve });
  await shows('Save settings');
  expect(document.querySelector('input[type="url"], input[type="password"], [role="combobox"]')).toBeNull();
  const site = 'input[name="site"]';
  expect(control<HTMLInputElement>(site).value).toBe('saved');
  await change(site, 'updated');
  button('Save settings').click();
  await shows('Umbod could not validate the connector configuration');
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, { configuration: { site: 'updated' }, http_targets: {} }, expect.any(AbortSignal));
  expect(control<HTMLInputElement>(site).value).toBe('updated');
  submit();
  await shows('The connector configuration changed');
  expect(document.querySelector('form')).toBeNull();
});

test('allows an OAuth2 provider for a bearer requirement and clears credentials after rejection', async (): Promise<void> => {
  const review = waiting('bearer', 60_000, { http_targets: [{
    target_id: 'listings', description: 'Get listings', origin, token_headers: {}, authentication: 'bearer',
    scopes: [], authentication_type: 'bearer', action: 'configure'
  }] });
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue({ kind: 'invalid', fields: [['body', 'http_targets', 'listings', 'client_secret']] });
  show({ get: () => Promise.resolve(review), approve });
  await shows('Get listings');
  await choose('OAuth2 client credentials (Basic)');
  await change('input[name="token_endpoint"]', 'https://provider.example/oauth/token');
  await change('input[name="scopes"]', 'read read');
  await change('input[name="client_id"]', 'client');
  await change('input[name="client_secret"]', secret);
  submit();
  expect(approve).not.toHaveBeenCalled();
  await change('input[name="scopes"]', 'read write');
  submit();
  await shows('The connection was not saved.');
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, { configuration: {}, http_targets: {
    listings: { origin, authentication_type: 'oauth2', token_endpoint: 'https://provider.example/oauth/token',
      scopes: ['read', 'write'], client_id: 'client', client_secret: secret }
  } }, expect.any(AbortSignal));
  expect(control<HTMLInputElement>('input[name="client_id"]').value).toBe('');
  expect(control<HTMLInputElement>('input[name="client_secret"]').value).toBe('');
  expect(document.body.textContent).not.toContain(secret);
});

test('closing review clears every named credential from the draft', async (): Promise<void> => {
  const review = waiting('none', 60_000, { http_targets: [
    { target_id: 'listings', description: 'Get listings', origin, token_headers: { key: 'X-Key', client: 'X-Client' }, authentication_type: 'header_token', action: 'configure' }
  ] });
  const unexpected = (): never => { throw new Error('Unexpected request'); };
  const state = new SdkSetupState(id, { get: () => Promise.resolve(review), approve: unexpected, cancel: unexpected, publish }, openConnector);
  rendered = mount(ConnectorSetupPage, { target: document.body, props: { state } });
  await shows('Get listings');
  const group = state.targets[0].draft;
  if (!(group instanceof HttpSetupDraft)) throw new Error('Missing HTTP setup');
  const draft = group.targets[0];
  await change('input[name="header_tokens.key"]', 'first');
  await change('input[name="header_tokens.client"]', 'second');
  expect(draft.fields.map(({ value }) => value)).toEqual(['first', 'second']);
  await unmount(rendered);
  rendered = undefined;
  expect(draft.fields.map(({ value }) => value)).toEqual(['', '']);
});

test('requires every masked token for fixed headers and clears them on destination edits and rejection', async (): Promise<void> => {
  const review = waiting('none', 60_000, { http_targets: [
    { target_id: 'listings', description: 'Get listings', origin, token_headers: { default: 'X-Api-Key', client_id: 'X-Client' }, authentication_type: 'header_token', action: 'replace' }
  ] });
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue({ kind: 'invalid', fields: [['body', 'http_targets', 'listings', 'header_tokens', 'default']] });
  show({ get: () => Promise.resolve(review), approve });
  await shows('Saving will replace this connection');
  const header = control<HTMLInputElement>('input[name="token_headers.default"]');
  expect(header.value).toBe('X-Api-Key');
  expect(header.readOnly).toBe(true);
  expect(document.querySelector('[role="combobox"]')).toBeNull();
  const selector = 'input[name="header_tokens.default"]';
  const token = control<HTMLInputElement>(selector);
  expect(token.type).toBe('password');
  expect(token.required).toBe(true);
  expect(token.value).toBe('');
  await change(selector, 'bad token');
  submit();
  await shows('visible ASCII');
  await change(selector, 'discard');
  await change('input[name="origin"]', corrected);
  expect(token.value).toBe('');
  submit();
  expect(approve).not.toHaveBeenCalled();
  await change(selector, 'key:1!');
  submit();
  await tick();
  expect(approve).not.toHaveBeenCalled();
  const client = 'input[name="header_tokens.client_id"]';
  expect(control<HTMLInputElement>(client).type).toBe('password');
  await change(client, 'second');
  submit();
  await shows('The connection was not saved');
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    configuration: {}, http_targets: { listings: { origin: corrected, authentication_type: 'header_token', header_tokens: { default: 'key:1!', client_id: 'second' } } }
  }, expect.any(AbortSignal));
  expect(control<HTMLInputElement>(selector).value).toBe('');
  expect(control<HTMLInputElement>(selector).getAttribute('aria-invalid')).toBe('true');
  expect(control<HTMLInputElement>(client).value).toBe('');
  expect(control<HTMLInputElement>(client).hasAttribute('aria-invalid')).toBe(false);
  expect(document.body.textContent).not.toContain('key:1!');
});

test('warns before replacement and isolates credentials, edits and validation by target', async (): Promise<void> => {
  const review = waiting('none', 60_000, { http_targets: [
    { target_id: 'listings', description: 'Get listings', origin, token_headers: {}, authentication_type: 'bearer', action: 'configure' },
    { target_id: 'archive', description: 'Save archive', origin, token_headers: {}, authentication_type: 'bearer', action: 'replace' }
  ] });
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue({ kind: 'invalid', fields: [['body', 'http_targets', 'archive', 'bearer_token']] });
  show({ get: () => Promise.resolve(review), approve });
  await shows('Saving will replace this connection');
  const first = 'fieldset:first-of-type input[type="password"]';
  const last = 'fieldset:last-of-type input[type="password"]';
  expect(control<HTMLInputElement>(last).value).toBe('');
  await change(first, secret);
  await change(last, 'discard');
  await change('fieldset:last-of-type input[type="url"]', corrected);
  expect(control<HTMLInputElement>(last).value).toBe('');
  submit();
  await shows('Enter a valid bearer token');
  expect(approve).not.toHaveBeenCalled();
  await change(last, 'fresh');
  submit();
  await shows('The connection was not saved');
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, { configuration: {}, http_targets: {
    listings: { origin, authentication_type: 'bearer', bearer_token: secret },
    archive: { origin: corrected, authentication_type: 'bearer', bearer_token: 'fresh' }
  } }, expect.any(AbortSignal));
  expect(control<HTMLInputElement>(first).value).toBe('');
  expect(control<HTMLInputElement>(last).value).toBe('');
  expect(control<HTMLInputElement>(first).getAttribute('aria-invalid')).not.toBe('true');
  expect(control<HTMLInputElement>(last).getAttribute('aria-invalid')).toBe('true');
});

test('clears credentials on destination and authentication edits and sends only the newly entered token once', async (): Promise<void> => {
  const write = Promise.withResolvers<SdkSetupResult>();
  const approve = vi.fn<SdkSetup['approve']>(() => write.promise);
  show({ get: () => Promise.resolve(waiting()), approve });
  await shows('Save connection');
  const password = 'input[type="password"]';
  expect(control<HTMLInputElement>(password).value).toBe('');
  await change(password, 'previous-token');
  await change('input[type="url"]', 'https://NEW-LISTINGS.example/');
  expect(control<HTMLInputElement>(password).value).toBe('');
  expect(document.body.textContent).toContain(`Bearer token destination: ${corrected}`);
  submit();
  await shows('Enter a valid bearer token');
  expect(approve).not.toHaveBeenCalled();
  await change(password, 'another-token');
  await choose('No authentication');
  expect(document.querySelector(password)).toBeNull();
  await choose('Bearer token');
  expect(control<HTMLInputElement>(password).value).toBe('');
  await change(password, secret);

  const form = control('form');
  submit(form);
  submit(form);
  await shows('Saving connection');
  expect(document.querySelector(password)).toBeNull();
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    configuration: {}, http_targets: { listings: { origin: corrected, authentication_type: 'bearer', bearer_token: secret } }
  }, expect.any(AbortSignal));

  expect(openConnector).not.toHaveBeenCalled();
  write.resolve(outcome(ready));
  await shows('Publish connector');
  expect(publish).not.toHaveBeenCalled();
  expect(openConnector).not.toHaveBeenCalled();
  const result = Promise.withResolvers<'published'>();
  publish.mockReturnValue(result.promise);
  const action = button('Publish connector');
  action.click();
  action.click();
  button('Finish without publishing').click();
  await shows('Publishing…');
  expect(openConnector).not.toHaveBeenCalled();
  expect(publish).toHaveBeenCalledExactlyOnceWith(id, connectorId, revisionId, expect.any(AbortSignal));
  result.resolve('published');
  await shows('Connector published.');
  button('Finish').click();
  await shows('Opening connector');
  expect(openConnector).toHaveBeenCalledExactlyOnceWith(connectorId);
  expect(document.documentElement.outerHTML).not.toContain(secret);
  expect(window.location.href).not.toContain(secret);
  expect(localStorage.length + sessionStorage.length).toBe(0);
});

test('clears the draft on cancel without saving and displays the authoritative outcome', async (): Promise<void> => {
  const pending = Promise.withResolvers<SdkSetupResult>();
  const cancel = vi.fn<SdkSetup['cancel']>(() => pending.promise);
  const approve = vi.fn<SdkSetup['approve']>();
  show({ get: () => Promise.resolve(waiting()), approve, cancel });
  await shows('Cancel setup');
  await change('input[type="password"]', secret);
  button('Cancel setup').click();
  await shows('Cancelling setup');
  expect(document.querySelector('form')).toBeNull();
  expect(cancel).toHaveBeenCalledExactlyOnceWith(id, expect.any(AbortSignal));
  expect(approve).not.toHaveBeenCalled();
  pending.resolve(outcome({ status: 'needs_attention', reason: 'cancelled' }));
  await shows('This setup was cancelled');
  expect(openConnector).not.toHaveBeenCalled();
});

test.each(['rejected', 'unknown', 'network'] as const)('does not retry or report success for %s publication', async (failure): Promise<void> => {
  if (failure === 'network') publish.mockRejectedValue(new Error(secret));
  else publish.mockResolvedValue(failure);
  show({ get: () => Promise.resolve(waiting('none')), approve: () => Promise.resolve(outcome(ready)) });
  await shows('Save connection');
  submit();
  await shows('Publish connector');
  button('Publish connector').click();
  await shows(failure === 'rejected' ? 'Publication was rejected' : 'Could not confirm publication');
  expect(document.body.textContent).not.toContain(secret);
  expect(document.body.textContent).not.toContain('Publish connector');
  expect(openConnector).not.toHaveBeenCalled();
  button(failure === 'rejected' ? 'Finish without publishing' : 'Finish').click();
  await shows('Opening connector');
  expect(publish).toHaveBeenCalledTimes(1);
});

test('rejects a save confirmed for a different connector', async (): Promise<void> => {
  show({ get: () => Promise.resolve(waiting('none')), approve: () => Promise.resolve(outcome({ ...ready, connector_id: id })) });
  await shows('Save connection');
  submit();
  await shows('This setup link is unavailable');
  expect(publish).not.toHaveBeenCalled();
  expect(openConnector).not.toHaveBeenCalled();
});

test('does not reuse approval after an uncertain save returns a different revision', async (): Promise<void> => {
  const changed = waiting('none');
  if (changed.kind !== 'review' || changed.review.status !== 'waiting_for_user') throw new Error('Expected review');
  const get = vi.fn<SdkSetup['get']>().mockResolvedValueOnce(waiting('none'))
    .mockResolvedValueOnce(outcome({ ...changed.review, active_revision_id: id }));
  show({ get, approve: () => Promise.resolve({ kind: 'unknown' }) });
  await shows('Save connection');
  submit();
  await shows('The connector revision changed');
  expect(document.querySelector('button')).toBeNull();
  expect(publish).not.toHaveBeenCalled();
  expect(openConnector).not.toHaveBeenCalled();
});

test('a concurrent save confirmed during cancellation never offers publication', async (): Promise<void> => {
  show({ get: () => Promise.resolve(waiting('none')), cancel: () => Promise.resolve(outcome(ready)) });
  await shows('Cancel setup');
  button('Cancel setup').click();
  await shows('Opening connector');
  expect(publish).not.toHaveBeenCalled();
  expect(document.body.textContent).not.toContain('Publish connector');
});

test('does not publish an expired review after saving', async (): Promise<void> => {
  vi.useFakeTimers();
  show({ get: () => Promise.resolve(waiting('none', 1000)), approve: () => Promise.resolve(outcome(ready)) });
  await shows('Save connection');
  submit();
  await shows('Publish connector');
  await vi.advanceTimersByTimeAsync(1000);
  button('Publish connector').click();
  await shows('This link expired');
  expect(publish).not.toHaveBeenCalled();
});

test('page hide aborts publication and restoration discards its late result and reviewed identity', async (): Promise<void> => {
  const request = Promise.withResolvers<'published'>();
  publish.mockReturnValue(request.promise);
  const get = vi.fn<SdkSetup['get']>().mockResolvedValueOnce(waiting('none')).mockResolvedValueOnce(outcome(ready));
  show({ get, approve: () => Promise.resolve(outcome(ready)) });
  await shows('Save connection');
  submit();
  await shows('Publish connector');
  button('Publish connector').click();
  window.dispatchEvent(new Event('pagehide'));
  expect(publish.mock.calls[0][3].aborted).toBe(true);
  window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
  await shows('Opening connector');
  request.resolve('published');
  await tick();
  expect(document.body.textContent).not.toContain('Connector published.');
  expect(publish).toHaveBeenCalledTimes(1);
  expect(openConnector).toHaveBeenCalledExactlyOnceWith(connectorId);
});

test('reopening a saved setup opens its connector without another write', async (): Promise<void> => {
  show({ get: () => Promise.resolve(outcome(ready)) });
  await shows('Opening connector');
  expect(openConnector).toHaveBeenCalledExactlyOnceWith(connectorId);
  expect(document.querySelector('form')).toBeNull();
});

test('re-reads after an uncertain save and blocks all writes while the read outcome is unknown', async (): Promise<void> => {
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue({ kind: 'unknown' });
  const get = vi.fn<SdkSetup['get']>()
    .mockResolvedValueOnce(waiting())
    .mockResolvedValueOnce({ kind: 'unknown' })
    .mockResolvedValueOnce(outcome(ready));
  show({ get, approve });
  await shows('Save connection');
  await change('input[type="password"]', secret);
  submit();
  await shows('Could not confirm the setup status');
  expect(document.querySelector('form')).toBeNull();
  expect(get).toHaveBeenCalledTimes(2);
  expect(document.body.textContent).not.toContain(secret);

  expect(publish).not.toHaveBeenCalled();
  button('Check status').click();
  await shows('Publish connector');
  expect(openConnector).not.toHaveBeenCalled();
  publish.mockResolvedValue('published');
  button('Publish connector').click();
  await shows('Connector published.');
  expect(publish).toHaveBeenCalledExactlyOnceWith(id, connectorId, revisionId, expect.any(AbortSignal));
  expect(get).toHaveBeenCalledTimes(3);
  expect(approve).toHaveBeenCalledTimes(1);
});

test('requires a new token when an uncertain save is verified to still be pending', async (): Promise<void> => {
  const read = Promise.withResolvers<SdkSetupResult>();
  const get = vi.fn<SdkSetup['get']>().mockResolvedValueOnce(waiting('none')).mockReturnValueOnce(read.promise);
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue({ kind: 'unknown' });
  show({ get, approve });
  await shows('Save connection');
  await change('input[type="url"]', corrected);
  await choose('Bearer token');
  await change('input[type="password"]', secret);
  submit();
  await shows('Checking the setup outcome');
  read.resolve(waiting('none'));
  await shows('The save was not confirmed');
  expect(control<HTMLInputElement>('input[type="url"]').value).toBe(corrected);
  expect(control<HTMLInputElement>('input[type="password"]').value).toBe('');
  expect(approve).toHaveBeenCalledTimes(1);
});

test('validates partial suggestions and retains exact corrections but not credentials after rejection', async (): Promise<void> => {
  const review = waiting('bearer', 60_000, {
    configuration_fields: [
      { name: 'site', label: 'Site', type: 'string', required: true, min_length: 2, max_length: 4, choices: [] },
      { name: 'mode', label: 'Mode', type: 'string', required: true, min_length: 1, max_length: 8, choices: ['Live', 'Test'] },
      { name: 'region', label: 'Region', type: 'string', required: false, min_length: 2, max_length: 4, choices: [] }
    ],
    configuration: { site: 'old', region: 'west' }
  });
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValueOnce({ kind: 'invalid', fields: [['body', 'configuration']] }).mockResolvedValue(outcome(ready));
  show({ get: () => Promise.resolve(review), approve });
  await shows('Save connection');
  const site = 'input[name="site"]';
  expect(control<HTMLInputElement>(site).value).toBe('old');
  button('Clear Region value').click();
  await change(site, 'x');
  await change('input[type="password"]', secret);
  submit();
  await shows('Mode is required.');
  await shows('Site must have at least 2 characters.');
  await change(site, 'wrong');
  await shows('Site must have at most 4 characters.');
  expect(approve).not.toHaveBeenCalled();
  await choose('Test', '[role="combobox"][aria-invalid="true"]');
  await change(site, ' 𐐀x ');
  submit();
  await shows('Nothing was saved. Umbod could not validate the connector configuration.');
  expect(control<HTMLInputElement>(site).value).toBe(' 𐐀x ');
  expect(control<HTMLInputElement>('input[type="password"]').value).toBe('');
  await change('input[type="password"]', 'replacement');
  submit();
  await shows('Publish connector');
  expect(approve).toHaveBeenLastCalledWith(id, {
    http_targets: { listings: { origin, authentication_type: 'bearer', bearer_token: 'replacement' } }, configuration: { site: ' 𐐀x ', mode: 'Test' }
  }, expect.any(AbortSignal));
});

test('edits partial scalar suggestions and sends typed choices only after confirmation', async (): Promise<void> => {
  const review = waiting('none', 60_000, {
    configuration_fields: [
      { name: 'active', label: 'Active', type: 'boolean', choices: [], required: true },
      { name: 'count', label: 'Count', type: 'integer', minimum: 0, maximum: 3, choices: [], required: true },
      { name: 'rate', label: 'Rate', type: 'number', choices: [0.25, 0.5], required: true }
    ],
    configuration: { active: false, count: 0 }
  });
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue(outcome(ready));
  show({ get: () => Promise.resolve(review), approve });
  await shows('Save connection');
  submit();
  await shows('Rate is required.');
  expect(approve).not.toHaveBeenCalled();
  await choose('0.25', '[role="combobox"][aria-invalid="true"]');
  submit();
  await shows('Publish connector');
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    configuration: { active: false, count: 0, rate: 0.25 }, http_targets: { listings: { origin, authentication_type: 'none' } }
  }, expect.any(AbortSignal));
});

test('sends an empty configuration when all declared fields are omitted', async (): Promise<void> => {
  const review = waiting('none', 60_000, {
    configuration_fields: [{ name: 'site', label: 'Site', type: 'string', required: false, min_length: 1, max_length: 10, choices: [] }],
    configuration: {}
  });
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue(outcome(ready));
  show({ get: () => Promise.resolve(review), approve });
  await shows('Save connection');
  submit();
  await shows('Publish connector');
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, { configuration: {}, http_targets: { listings: { origin, authentication_type: 'none' } } }, expect.any(AbortSignal));
});

test('an unavailable runtime keeps approval open but clears submitted credentials', async (): Promise<void> => {
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue({ kind: 'check_unavailable' });
  show({ get: () => Promise.resolve(waiting()), approve });
  await shows('Save connection');
  await change('input[type="password"]', secret);
  submit();
  await shows('Try again later');
  expect(control<HTMLInputElement>('input[type="password"]').value).toBe('');
  expect(approve).toHaveBeenCalledOnce();
  expect(openConnector).not.toHaveBeenCalled();
});

test('a failed runtime check keeps the review open without retaining the token or navigating', async (): Promise<void> => {
  show({ get: () => Promise.resolve(waiting()), approve: () => Promise.resolve({ kind: 'invalid', fields: [['body', 'configuration']] }) });
  await shows('Save connection');
  await change('input[type="password"]', secret);
  submit();
  await shows('Nothing was saved. Umbod could not validate');
  expect(control<HTMLInputElement>('input[type="password"]').value).toBe('');
  expect(openConnector).not.toHaveBeenCalled();
});

test('shows safe field errors and clears the submitted token when approval is rejected', async (): Promise<void> => {
  const approve = vi.fn<SdkSetup['approve']>().mockResolvedValue({ kind: 'invalid', fields: [['body', 'http_targets', 'listings', 'bearer_token']] });
  show({ get: () => Promise.resolve(waiting()), approve });
  await shows('Save connection');
  await change('input[type="password"]', secret);
  submit();
  await shows('The connection was not saved');
  const token = control<HTMLInputElement>('input[type="password"]');
  expect(token.value).toBe('');
  expect(token.getAttribute('aria-invalid')).toBe('true');
  expect(document.body.textContent).not.toContain(secret);
});

test('clears the draft at the approval deadline and reads the expired status without writing', async (): Promise<void> => {
  vi.useFakeTimers();
  const get = vi.fn<SdkSetup['get']>()
    .mockResolvedValueOnce(waiting('bearer', 1000))
    .mockResolvedValueOnce(outcome({ status: 'needs_attention', reason: 'expired' }));
  const approve = vi.fn<SdkSetup['approve']>();
  show({ get, approve });
  await shows('Save connection');
  await change('input[type="password"]', secret);
  await vi.advanceTimersByTimeAsync(1000);
  await tick();
  expect(document.querySelector('form')).toBeNull();
  expect(document.body.textContent).toContain('This link expired');
  expect(approve).not.toHaveBeenCalled();
});

test('removes previously visible review details when a write discovers access loss', async (): Promise<void> => {
  show({ get: () => Promise.resolve(waiting()), approve: () => Promise.resolve({ kind: 'unavailable' }) });
  await shows('Save connection');
  await change('input[type="password"]', secret);
  submit();
  await shows('This setup link is unavailable');
  expect(document.querySelector('form')).toBeNull();
  expect(document.body.textContent).not.toContain('Listings');
});

test('does not request protected details for a malformed link', async (): Promise<void> => {
  const get = vi.fn<SdkSetup['get']>();
  show({ get }, null);
  await shows('This setup link is unavailable');
  expect(document.querySelector('form')).toBeNull();
  expect(get).not.toHaveBeenCalled();
});

test('clears unsaved input when the document is put aside and re-reads on restoration', async (): Promise<void> => {
  const get = vi.fn<SdkSetup['get']>(() => Promise.resolve(waiting()));
  show({ get });
  await shows('Save connection');
  await change('input[type="password"]', secret);
  window.dispatchEvent(new Event('pagehide'));
  expect(document.querySelector('form')).toBeNull();
  window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
  await shows('Save connection');
  expect(control<HTMLInputElement>('input[type="password"]').value).toBe('');
  expect(get).toHaveBeenCalledTimes(2);
});

test('on disposal aborts outstanding work and ignores its eventual result', async (): Promise<void> => {
  const reply = Promise.withResolvers<SdkSetupResult>();
  const get = vi.fn<SdkSetup['get']>(() => reply.promise);
  show({ get });
  await shows('Loading connector setup');
  const signal = get.mock.calls[0]?.[1];
  expect(signal?.aborted).toBe(false);
  if (!rendered) throw new Error('Setup was not mounted');
  await unmount(rendered);
  rendered = undefined;
  expect(signal?.aborted).toBe(true);
  reply.resolve(waiting());
  await tick();
  expect(document.body.textContent).not.toContain('Listings');
});
