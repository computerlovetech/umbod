import { expect, test, vi } from 'vitest';
import { mcpSetupReviewSchema, type McpProposal, type McpSetup } from '#lib/admin/mcp-setup.js';
import { McpSetupReviewState } from './mcp-setup-review-state.svelte.js';
import { McpHandoff } from '../admin/downstream-mcp-connectors/mcp-handoff.js';
import { McpEndpointSetupState } from '../admin/downstream-mcp-connectors/mcp-endpoint-setup-state.svelte.js';

const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
const proposal: McpProposal = { status: 'waiting_for_user', setup_id: id, operation: 'create', connector_id: '', authentication: { auth_type: 'unspecified' }, credential_action: 'preserve', credential_configured: false, endpoint_url: 'https://provider.test/mcp', display_name: 'Acme', capability_description: 'Search projects', tool_name_prefix: 'Project_Kit', public_path: '/mcp/proxies/work-tools', expires_at: '2099-10-10T12:00:00Z' };

test('loading a pending review automatically hands only the ID to Administration', async (): Promise<void> => {
  const api: McpSetup = { reprepare: vi.fn(), approve: vi.fn(), get: () => Promise.resolve(proposal), cancel: () => Promise.resolve({ status: 'needs_attention', reason: 'cancelled' }) };
  const configure = vi.fn();
  const state = new McpSetupReviewState(id, api, vi.fn(), configure);
  await state.load();
  expect(configure).toHaveBeenCalledExactlyOnceWith(id);
  state.dispose();
});

test.each(['https://provider.test/mcp?version=1', 'http://127.0.0.1:8080/mcp'])('preserves a saved shared endpoint: %s', (endpoint: string): void => {
  const review = mcpSetupReviewSchema.parse({
    ...proposal, operation: 'configure', connector_id: 'tracker', endpoint_url: endpoint,
    review_version: 0, current_endpoint_url: endpoint, current_authentication: { auth_type: 'none', authorization_mode: 'shared' },
    authentication: { auth_type: 'none', authorization_mode: 'shared' }
  });
  expect(review).toMatchObject({ endpoint_url: endpoint });
});

test.each(['expired', 'cancelled', 'deleted', 'configuration_changed'] as const)('does not open Administration for %s requests', async (reason): Promise<void> => {
  const api: McpSetup = { reprepare: vi.fn(), approve: vi.fn(), get: () => Promise.resolve({ status: 'needs_attention', reason }), cancel: vi.fn() };
  const configure = vi.fn();
  const state = new McpSetupReviewState(id, api, vi.fn(), configure);
  await state.load();
  expect(state.review).toEqual({ status: 'needs_attention', reason });
  expect(configure).not.toHaveBeenCalled();
});

test('failed navigation waits for explicit retry', async (): Promise<void> => {
  const configure = vi.fn().mockRejectedValueOnce(new Error('Navigation failed'));
  const api: McpSetup = { reprepare: vi.fn(), approve: vi.fn(), get: () => Promise.resolve(proposal), cancel: vi.fn() };
  const state = new McpSetupReviewState(id, api, vi.fn(), configure);
  await state.load();
  expect(state.failed).toBe(true);
  expect(configure).toHaveBeenCalledOnce();
  await state.load();
  expect(state.failed).toBe(false);
  expect(configure).toHaveBeenCalledTimes(2);
});

test('a locally expired proposal never enters the wizard', async (): Promise<void> => {
  const api: McpSetup = { reprepare: vi.fn(), approve: vi.fn(), get: () => Promise.resolve({ ...proposal, expires_at: '2000-01-01T00:00:00Z' }), cancel: vi.fn() };
  const configure = vi.fn();
  const state = new McpSetupReviewState(id, api, vi.fn(), configure);
  await state.load();
  expect(state.review).toEqual({ status: 'needs_attention', reason: 'expired' });
  expect(configure).not.toHaveBeenCalled();
});

test('changed metadata invalidates a reviewed proposal before registration', async (): Promise<void> => {
  const get = vi.fn().mockResolvedValue({ ...proposal, tool_name_prefix: 'Changed' });
  const finish = vi.fn();
  const handoff = new McpHandoff({ get, cancel: vi.fn() }, finish);
  await expect(handoff.wizard(proposal).current()).resolves.toBe(false);
  expect(finish).toHaveBeenCalledExactlyOnceWith({ status: 'failed' });
});

test('closing during verification ignores a late registration without cancelling setup', async (): Promise<void> => {
  const get = vi.fn().mockResolvedValue({ status: 'registered', connector_id: 'acme', authorization_mode: 'personal' });
  const cancel = vi.fn();
  const finish = vi.fn();
  const handoff = new McpHandoff({ get, cancel }, finish);
  const pending = handoff.wizard(proposal).current();
  handoff.stopPending();
  await expect(pending).resolves.toBe(false);
  expect(finish).not.toHaveBeenCalled();
  expect(cancel).not.toHaveBeenCalled();
});

test('a failed Administration recheck ends the handoff instead of reopening it', async (): Promise<void> => {
  const get = vi.fn().mockRejectedValue(new Error('Offline'));
  const finish = vi.fn();
  const handoff = new McpHandoff({ get, cancel: vi.fn() }, finish);
  await expect(handoff.resume(id)).resolves.toBeUndefined();
  expect(finish).toHaveBeenCalledExactlyOnceWith({ status: 'failed' });
  expect(get).toHaveBeenCalledOnce();
});

test.each(['shared', 'personal'] as const)('registered %s setup opens only its connector', async (authorization_mode): Promise<void> => {
  const api: McpSetup = { reprepare: vi.fn(), approve: vi.fn(), get: () => Promise.resolve({ status: 'registered', connector_id: 'acme', authorization_mode }), cancel: vi.fn() };
  const open = vi.fn();
  const configure = vi.fn();
  const state = new McpSetupReviewState(id, api, open, configure);
  await state.load();
  expect(open).toHaveBeenCalledWith('acme');
  expect(configure).not.toHaveBeenCalled();
});

test.each(['bearer', 'basic', 'custom'] as const)('prefills editable shared token access and %s header', async (header_type): Promise<void> => {
  const authentication = { auth_type: 'static_bearer', authorization_mode: 'shared', header_type, custom_header_name: header_type === 'custom' ? 'X-Key' : '' } as const;
  const draft = { ...proposal, authentication };
  const handoff = new McpHandoff({ get: () => Promise.resolve(draft), cancel: vi.fn() }, vi.fn());
  const checkAccess = vi.fn().mockResolvedValue({ anonymous_initialization: { kind: 'anonymous_initialization_succeeded' }, oauth: { kind: 'oauth_not_confirmed' } });
  const complete = vi.fn();
  const wizard = new McpEndpointSetupState({ api: () => ({ checkAccess, search: vi.fn() }), personalAvailable: () => true, accessLost: vi.fn(), complete }, handoff.wizard(draft));
  await wizard.checkAccess();
  expect(wizard.selectedMode).toBe('static_bearer');
  wizard.configure();
  expect(complete).toHaveBeenCalledWith('static_bearer', expect.objectContaining({ staticAuth: authentication }));
  wizard.selectMode('none');
  wizard.configure();
  expect(complete).toHaveBeenLastCalledWith('none', expect.not.objectContaining({ staticAuth: authentication }));
});

test('an empty creation request waits for browser input before checking access', async (): Promise<void> => {
  const draft = { ...proposal, endpoint_url: '', display_name: '', capability_description: '', tool_name_prefix: '', public_path: '' };
  const handoff = new McpHandoff({ get: () => Promise.resolve(draft), cancel: vi.fn() }, vi.fn());
  const checkAccess = vi.fn().mockResolvedValue({ anonymous_initialization: { kind: 'anonymous_initialization_succeeded' }, oauth: { kind: 'oauth_not_confirmed' } });
  const wizard = new McpEndpointSetupState({ api: () => ({ checkAccess, search: vi.fn() }), personalAvailable: () => true, accessLost: vi.fn(), complete: vi.fn() }, handoff.wizard(draft));
  expect(wizard.manualUrl).toBe('');
  await wizard.checkAccess();
  expect(checkAccess).not.toHaveBeenCalled();
  wizard.changeManualUrl(proposal.endpoint_url);
  await wizard.checkAccess();
  expect(checkAccess).toHaveBeenCalledExactlyOnceWith(proposal.endpoint_url);
  expect(wizard.selectedMode).toBeUndefined();
});

test('prefilling the manual wizard does not probe and stale setup cannot trigger a new check', async (): Promise<void> => {
  const get = vi.fn<McpSetup['get']>().mockResolvedValueOnce(proposal).mockResolvedValue({ status: 'needs_attention', reason: 'expired' });
  const review = vi.fn();
  const handoff = new McpHandoff({ get, cancel: vi.fn() }, review);
  const checkAccess = vi.fn().mockResolvedValue({ anonymous_initialization: { kind: 'anonymous_access_rejected', status_code: 401 }, oauth: { kind: 'oauth_not_confirmed' } });
  const complete = vi.fn();
  const wizard = new McpEndpointSetupState({ api: () => ({ checkAccess, search: vi.fn() }), personalAvailable: () => true, accessLost: vi.fn(), complete }, handoff.wizard(proposal));
  expect(wizard.manualUrl).toBe(proposal.endpoint_url);
  expect(checkAccess).not.toHaveBeenCalled();
  await wizard.checkAccess();
  expect(wizard.selectedMode).toBeUndefined();
  wizard.finish('static_bearer');
  expect(complete.mock.calls).toMatchObject([['static_bearer', { displayName: 'Acme', description: 'Search projects', handoff: { id, toolNamePrefix: 'Project_Kit', pathSuffix: 'work-tools' } }]]);
  wizard.back();
  await wizard.checkAccess();
  expect(checkAccess).toHaveBeenCalledTimes(1);
  expect(review).toHaveBeenCalledWith({ status: 'needs_attention', reason: 'expired' });
});
