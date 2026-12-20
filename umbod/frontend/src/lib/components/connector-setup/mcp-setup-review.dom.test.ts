import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { McpConfiguration, McpSetup } from '#lib/admin/mcp-setup.js';
import McpSetupReview from './McpSetupReview.svelte';
import { McpSetupReviewState } from './mcp-setup-review-state.svelte.js';

const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
const metadata = {
  endpoint_url: 'https://provider.test/mcp', display_name: 'Acme', capability_description: 'Search projects',
  tool_name_prefix: 'Project_Kit', public_path: '/mcp/proxies/work-tools'
};
const proposal: McpConfiguration = {
  review_version: 0, current_endpoint_url: metadata.endpoint_url,
  current_authentication: { auth_type: 'static_bearer', authorization_mode: 'shared', header_type: 'bearer', custom_header_name: '' },
  ...metadata, status: 'waiting_for_user', setup_id: id, operation: 'configure', connector_id: 'acme',
  authentication: { auth_type: 'static_bearer', authorization_mode: 'shared', header_type: 'custom', custom_header_name: 'X-Key' },
  credential_action: 'replace', credential_configured: true, expires_at: '2099-10-10T12:00:00Z'
};
let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
});

function input(name: string): HTMLInputElement {
  const field = document.querySelector<HTMLInputElement>(`input[name="${name}"]`);
  if (!field) throw new Error(`Missing ${name}`);
  return field;
}

function submit(): void {
  const form = document.querySelector('form');
  if (!form) throw new Error('Missing approval form');
  form.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
}

function change(name: string, value: string): void {
  const field = input(name);
  field.value = value;
  field.dispatchEvent(new Event('input', { bubbles: true }));
}

async function choose(index: number, label: string): Promise<void> {
  const trigger = document.querySelectorAll<HTMLButtonElement>('[role=combobox]').item(index);
  expect(trigger).toBeTruthy();
  trigger.click();
  await tick();
  const option = Array.from(document.querySelectorAll<HTMLElement>('[role=option]')).find((item) => item.textContent?.trim() === label);
  if (!option) throw new Error(`Missing option: ${label}`);
  option.click();
  await tick();
}

async function show(draft: McpConfiguration): Promise<{
  approve: McpSetup['approve']; reprepare: McpSetup['reprepare']; get: McpSetup['get']; open: (id: string) => void
}> {
  const approve = vi.fn<McpSetup['approve']>().mockResolvedValue({ status: 'registered', connector_id: 'acme', authorization_mode: 'shared' });
  const get = vi.fn<McpSetup['get']>(() => Promise.resolve(draft));
  const reprepare = vi.fn<McpSetup['reprepare']>((_, body) => {
    draft = { ...draft, ...body, review_version: body.review_version + 1 };
    return Promise.resolve(draft);
  });
  const open = vi.fn();
  const wizard = vi.fn();
  const state = new McpSetupReviewState(id, { get, reprepare, approve, cancel: vi.fn() }, open, wizard);
  component = mount(McpSetupReview, { target: document.body, props: { state } });
  await vi.waitFor(() => expect(input('display_name').value).toBe('Acme'));
  expect(wizard).not.toHaveBeenCalled();
  return { approve, reprepare, get, open };
}

test.each([
  ['auth_rejected', 'rejected authentication'],
  ['unreachable', 'try again later'],
  ['timeout', 'did not respond in time'],
  ['invalid_mcp_protocol', 'Check the URL and path']
])('keeps approval editable after %s and submits a corrected token once', async (code, message): Promise<void> => {
  const { approve, open } = await show(proposal);
  vi.mocked(approve).mockRejectedValueOnce(new HttpError(422, 'private', {
    detail: { code, phase: 'validation', retryable: false, context: {}, message: 'private' }
  }));
  expect(approve).not.toHaveBeenCalled();
  input('bearer_token').value = 'first';
  input('confirm_loss').click();
  submit();
  await vi.waitFor(() => expect(document.querySelector('[role="alert"]')?.textContent).toContain(message));
  expect(approve).toHaveBeenCalledOnce();
  expect(input('bearer_token').value).toBe('');
  expect(document.body.textContent).not.toContain('private');
  expect(open).not.toHaveBeenCalled();
  input('bearer_token').value = 'second';
  input('confirm_loss').click();
  submit();
  await vi.waitFor(() => expect(open).toHaveBeenCalledWith('acme'));
  expect(approve).toHaveBeenCalledTimes(2);
  expect(approve).toHaveBeenLastCalledWith(id, expect.objectContaining({ bearer_token: 'second' }), expect.any(AbortSignal));
});

test.each([
  [422, 'invalid_downstream_setup', 'Check the endpoint'],
  [503, 'connector_setup_unavailable', 'Try again later']
] as const)('permits explicit correction after %s %s without automatic retries', async (status, code, message): Promise<void> => {
  const { approve, open } = await show(proposal);
  vi.mocked(approve).mockRejectedValueOnce(new HttpError(status, 'private', { detail: { code } }));
  input('bearer_token').value = 'first';
  input('confirm_loss').click();
  submit();
  await vi.waitFor(() => expect(document.querySelector('[role="alert"]')?.textContent).toContain(message));
  expect(approve).toHaveBeenCalledOnce();
  expect(input('bearer_token').value).toBe('');
  expect(open).not.toHaveBeenCalled();
  input('bearer_token').value = 'new';
  input('confirm_loss').click();
  submit();
  await vi.waitFor(() => expect(open).toHaveBeenCalledWith('acme'));
  expect(approve).toHaveBeenCalledTimes(2);
});

test.each([
  [422, 'unrecognized'],
  [409, 'downstream_setup_conflict'],
  [503, 'connector_setup_write_unconfirmed']
] as const)('requires status verification after %s %s instead of resubmission', async (status, code): Promise<void> => {
  const { approve, open } = await show(proposal);
  vi.mocked(approve).mockRejectedValueOnce(new HttpError(status, 'private', { detail: { code } }));
  input('bearer_token').value = 'first';
  input('confirm_loss').click();
  submit();
  await vi.waitFor(() => expect(document.querySelector('form')).toBeNull());
  expect(document.body.textContent).toContain('Check status');
  expect(document.body.textContent).not.toContain('private');
  expect(approve).toHaveBeenCalledOnce();
  expect(open).not.toHaveBeenCalled();
});

test('changing destination and header clears credentials, reviews only public settings and requires new consent', async (): Promise<void> => {
  const { approve, reprepare, open } = await show(proposal);
  const token = input('bearer_token');
  expect(token.type).toBe('password');
  token.value = 'old';
  input('confirm_loss').click();
  change('display_name', 'Edited');
  const endpoint_url = metadata.endpoint_url + '/';
  change('endpoint_url', endpoint_url);
  expect(token.value).toBe('');
  await tick();
  expect(document.querySelector('input[type=password]')).toBeNull();
  expect(document.body.textContent).not.toContain('Approve changes');
  change('custom_header_name', 'X-New');
  submit();
  await vi.waitFor(() => expect(input('confirm_loss').checked).toBe(false));
  const authentication = { ...proposal.authentication, custom_header_name: 'X-New' };
  expect(reprepare).toHaveBeenCalledExactlyOnceWith(id, {
    endpoint_url, review_version: 0, authentication, credential_action: 'replace'
  }, proposal.current_endpoint_url, expect.any(AbortSignal));
  expect(approve).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain('X-New');
  expect(input('display_name').value).toBe('Edited');
  input('bearer_token').value = 'new';
  submit();
  await tick();
  expect(approve).not.toHaveBeenCalled();
  expect(input('bearer_token').value).toBe('');
  input('confirm_loss').click();
  input('bearer_token').value = 'new';
  submit();
  await vi.waitFor(() => expect(open).toHaveBeenCalledWith('acme'));
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    ...metadata, display_name: 'Edited', endpoint_url, review_version: 1,
    authentication, credential_action: 'replace', bearer_token: 'new'
  }, expect.any(AbortSignal));
});

const currentEndpoint = 'https://example.org:8443/mcp';

test('a header correction keeps the current port through review and explicit approval', async (): Promise<void> => {
  const { approve, reprepare } = await show({ ...proposal, endpoint_url: currentEndpoint, current_endpoint_url: currentEndpoint });
  input('bearer_token').value = 'old';
  input('confirm_loss').click();
  change('custom_header_name', 'X-New');
  await tick();
  submit();
  await vi.waitFor(() => expect(input('confirm_loss').checked).toBe(false));
  const settings = { endpoint_url: currentEndpoint, authentication: { ...proposal.authentication, custom_header_name: 'X-New' }, credential_action: 'replace' };
  expect(reprepare).toHaveBeenCalledExactlyOnceWith(id, { ...settings, review_version: 0 }, currentEndpoint, expect.any(AbortSignal));
  expect(approve).not.toHaveBeenCalled();
  expect(input('bearer_token').value).toBe('');
  input('bearer_token').value = 'fresh';
  input('confirm_loss').click();
  submit();
  await vi.waitFor(() => expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    ...metadata, ...settings, review_version: 1, bearer_token: 'fresh'
  }, expect.any(AbortSignal)));
});

test.each([
  'https://example.org:9443/mcp', 'https://example.org:8443/other', 'https://example.org/token/private'
])('rejects a nonpublic edit to the current endpoint before review: %s', async (value: string): Promise<void> => {
  const { reprepare } = await show({ ...proposal, endpoint_url: currentEndpoint, current_endpoint_url: currentEndpoint });
  change('endpoint_url', value);
  await tick();
  submit();
  await tick();
  expect(document.body.textContent).toContain('Check the public endpoint');
  expect(reprepare).not.toHaveBeenCalled();
});

test('direct approval of unchanged shared OAuth never exposes replacement or correction', async (): Promise<void> => {
  const authentication = { auth_type: 'oauth', authorization_mode: 'shared' } as const;
  const { approve, reprepare } = await show({ ...proposal, authentication, current_authentication: authentication, credential_action: 'preserve' });
  expect(input('endpoint_url').readOnly).toBe(true);
  expect(document.querySelector('[role=combobox], input[type=password]')).toBeNull();
  input('endpoint_url').value += '/';
  submit();
  await tick();
  expect(approve).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain('must stay unchanged');
  input('endpoint_url').value = metadata.endpoint_url;
  submit();
  await vi.waitFor(() => expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    ...metadata, review_version: 0, authentication, credential_action: 'preserve', bearer_token: ''
  }, expect.any(AbortSignal)));
  expect(reprepare).not.toHaveBeenCalled();
});

test('removing saved credentials requires explicit confirmation after review without a token', async (): Promise<void> => {
  const { approve, reprepare } = await show(proposal);
  const token = input('bearer_token');
  token.value = 'old';
  input('confirm_loss').click();
  await choose(0, 'Remove credentials');
  expect(token.value).toBe('');
  submit();
  await vi.waitFor(() => expect(input('confirm_loss').checked).toBe(false));
  expect(document.body.textContent).toContain('Permanently delete');
  expect(document.querySelector('input[type=password]')).toBeNull();
  const authentication = { auth_type: 'none', authorization_mode: 'shared' };
  expect(reprepare).toHaveBeenCalledExactlyOnceWith(id, {
    endpoint_url: metadata.endpoint_url, review_version: 0, authentication, credential_action: 'remove'
  }, proposal.current_endpoint_url, expect.any(AbortSignal));
  submit();
  expect(approve).not.toHaveBeenCalled();
  input('confirm_loss').click();
  submit();
  await vi.waitFor(() => expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    ...metadata, review_version: 1, authentication, credential_action: 'remove', bearer_token: ''
  }, expect.any(AbortSignal)));
});

test('keeping credentials restores the pinned endpoint and header', async (): Promise<void> => {
  const { reprepare } = await show({ ...proposal, endpoint_url: 'https://other.test/mcp' });
  await choose(0, 'Keep current credentials');
  expect(input('endpoint_url').readOnly).toBe(true);
  expect(input('endpoint_url').value).toBe(metadata.endpoint_url);
  submit();
  await vi.waitFor(() => expect(reprepare).toHaveBeenCalledExactlyOnceWith(id, {
    endpoint_url: metadata.endpoint_url, review_version: 0, authentication: proposal.current_authentication, credential_action: 'preserve'
  }, proposal.current_endpoint_url, expect.any(AbortSignal)));
});

test('same public settings at a later version cannot receive a stale token', async (): Promise<void> => {
  const { get, approve } = await show(proposal);
  vi.mocked(get).mockResolvedValueOnce({ ...proposal, review_version: 2 });
  input('bearer_token').value = 'old';
  input('confirm_loss').click();
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Check status'));
  expect(approve).not.toHaveBeenCalled();
});

test('an anonymous update reviews a new destination before preserving anonymous access', async (): Promise<void> => {
  const authentication = { auth_type: 'none', authorization_mode: 'shared' } as const;
  const { get, approve, reprepare } = await show({
    ...proposal, authentication, current_authentication: authentication, credential_configured: false, credential_action: 'preserve'
  });
  change('endpoint_url', 'https://provider.test/mcp?token=private');
  await tick();
  submit();
  await tick();
  expect(reprepare).not.toHaveBeenCalled();
  expect(document.body.textContent).not.toContain('private');
  const endpoint_url = 'https://new.test/mcp';
  change('endpoint_url', endpoint_url);
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Approve changes'));
  expect(approve).not.toHaveBeenCalled();
  expect(get).toHaveBeenCalledOnce();
  expect(reprepare).toHaveBeenCalledExactlyOnceWith(id, {
    endpoint_url, review_version: 0, authentication, credential_action: 'preserve'
  }, proposal.current_endpoint_url, expect.any(AbortSignal));
  expect(document.querySelector('input[type=password], input[type=checkbox]')).toBeNull();
  submit();
  await vi.waitFor(() => expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    ...metadata, endpoint_url, review_version: 1, authentication, credential_action: 'preserve', bearer_token: ''
  }, expect.any(AbortSignal)));
});

test('disposing the review clears the entered credential', async (): Promise<void> => {
  await show(proposal);
  const token = input('bearer_token');
  token.value = 'private';
  if (!component) throw new Error('Review was not mounted');
  await unmount(component);
  component = undefined;
  expect(token.value).toBe('');
});

test('uncertain correction requires a reread instead of blind retry', async (): Promise<void> => {
  const { approve, reprepare } = await show(proposal);
  vi.mocked(reprepare).mockRejectedValueOnce(new Error('private'));
  await choose(1, 'Authorization: Basic');
  submit();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Check status'));
  expect(document.body.textContent).not.toContain('private');
  expect(reprepare).toHaveBeenCalledOnce();
  expect(approve).not.toHaveBeenCalled();
});
