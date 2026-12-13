import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import type { McpConfiguration, McpSetup } from '#lib/admin/mcp-setup.js';
import McpSetupReview from './McpSetupReview.svelte';
import { McpSetupReviewState } from './mcp-setup-review-state.svelte.js';

const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
const metadata = {
  endpoint_url: 'https://provider.test/mcp', display_name: 'Acme', capability_description: 'Search projects',
  tool_name_prefix: 'Project_Kit', public_path: '/mcp/proxies/work-tools'
};
const proposal: McpConfiguration = {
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

async function show(draft: McpConfiguration): Promise<{ approve: McpSetup['approve']; open: (id: string) => void }> {
  const approve = vi.fn<McpSetup['approve']>().mockResolvedValue({ status: 'registered', connector_id: 'acme', authorization_mode: 'shared' });
  const open = vi.fn();
  const wizard = vi.fn();
  const state = new McpSetupReviewState(id, { get: () => Promise.resolve(draft), approve, cancel: vi.fn() }, open, wizard);
  component = mount(McpSetupReview, { target: document.body, props: { state } });
  await vi.waitFor(() => expect(input('display_name').value).toBe('Acme'));
  expect(wizard).not.toHaveBeenCalled();
  return { approve, open };
}

test('replacement clears the token when the endpoint changes and sends only a fresh token with edited metadata', async (): Promise<void> => {
  const { approve, open } = await show(proposal);
  expect(document.body.textContent).toContain('X-Key');
  expect(document.body.textContent).toContain('unpublishes');
  const token = input('bearer_token');
  expect(token.type).toBe('password');
  token.value = 'old';
  input('endpoint_url').value += '/';
  input('endpoint_url').dispatchEvent(new Event('input', { bubbles: true }));
  expect(token.value).toBe('');
  submit();
  await tick();
  expect(approve).not.toHaveBeenCalled();
  token.value = 'new';
  input('display_name').value = 'Edited';
  submit();
  expect(token.value).toBe('');
  await vi.waitFor(() => expect(open).toHaveBeenCalledWith('acme'));
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    ...metadata, display_name: 'Edited', endpoint_url: metadata.endpoint_url + '/',
    authentication: proposal.authentication, credential_action: 'replace', bearer_token: 'new'
  }, expect.any(AbortSignal));
});

test('preserving authenticated access requires the exact reviewed endpoint', async (): Promise<void> => {
  const { approve } = await show({ ...proposal, credential_action: 'preserve' });
  expect(input('endpoint_url').readOnly).toBe(true);
  expect(document.querySelector('input[type=password]')).toBeNull();
  input('endpoint_url').value += '/';
  submit();
  await tick();
  expect(approve).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain('must stay unchanged');
});

test.each(['remove', 'preserve'] as const)('%s without authentication allows endpoint changes without a token', async (credential_action): Promise<void> => {
  const authentication = { auth_type: 'none', authorization_mode: 'shared' } as const;
  const { approve, open } = await show({ ...proposal, authentication, credential_action });
  expect(input('endpoint_url').readOnly).toBe(false);
  expect(document.querySelector('input[type=password]')).toBeNull();
  const endpoint_url = 'https://new.test/mcp';
  input('endpoint_url').value = endpoint_url;
  submit();
  await vi.waitFor(() => expect(open).toHaveBeenCalledWith('acme'));
  expect(approve).toHaveBeenCalledExactlyOnceWith(id, {
    ...metadata, endpoint_url, authentication, credential_action, bearer_token: ''
  }, expect.any(AbortSignal));
});
