import { describe, expect, test, vi } from 'vitest';
import { AuthenticationRequiredError, HttpError, NetworkError } from '#lib/admin/infrastructure/transport.js';
import { discoveryFixture, overviewFixture, readyFixture, setupFixture } from '#lib/admin/personal-mcp-servers/setup.test-support.js';
import type { PersonalOverview, SetupRequest } from '#lib/admin/personal-mcp-servers/domain/setup.js';
import { PersonalOAuthSetupState } from './personal-oauth-setup-state.svelte';

class Harness {
  readonly servers = {
    get: vi.fn<(id: string) => Promise<PersonalOverview>>().mockResolvedValue(overviewFixture()),
    check: vi.fn<(id: string, input: SetupRequest) => Promise<PersonalOverview>>().mockResolvedValue(readyFixture())
  };
  readonly validation = vi.fn();
  readonly publication = vi.fn();
  readonly denied = vi.fn();
  readonly lock = vi.fn();
  readonly state = new PersonalOAuthSetupState(this.servers, this.validation, this.publication, this.denied, this.lock);
}

describe('personal setup overview', (): void => {
  test('one request reconciles publication and readiness and fences duplicate checks', async (): Promise<void> => {
    const { state, servers, validation, publication, lock } = new Harness();
    const result = readyFixture();
    result.connector.publication_status = 'published';
    servers.check.mockResolvedValue(result);
    const loading = state.load('personal');
    expect(state.sidebarLabel('personal')).toBe('Loading check');
    await loading;
    expect(state.sidebarLabel('personal')).toBe('Check required');
    const pending = state.check();
    expect(state.locked).toBe(true);
    await state.check();
    await pending;
    expect(servers.get).toHaveBeenCalledOnce();
    expect(servers.check).toHaveBeenCalledExactlyOnceWith('personal', { expected_revision: 'setup-1' });
    expect(validation).toHaveBeenLastCalledWith('personal', true);
    expect(publication).toHaveBeenLastCalledWith('personal', 'published');
    expect(lock.mock.calls).toEqual([[true], [false]]);
    expect(state.sidebarLabel('personal')).toBe('Configuration ready');
    expect(state.editProposal).toBeUndefined();
  });

  test.each(['preconfigured_public', 'preconfigured_confidential'] as const)('reviews the final %s issuer without a recovery request', async (kind): Promise<void> => {
    const { state, servers } = new Harness();
    const result = overviewFixture('changes_required', setupFixture({ status: 'discovered', discovery: discoveryFixture(), checked_at: '2026-01-01T00:00:00Z' }));
    const client = { client_id: 'app', issuer_url: 'https://manual.test' };
    result.policy.client = kind === 'preconfigured_public' ? { kind, ...client } : { kind, ...client, client_secret_configured: true, token_endpoint_auth_method: 'client_secret_basic' };
    result.policy.requested_scopes = ['records:read'];
    servers.check.mockResolvedValue(result);
    await state.load('personal');
    await state.check();
    expect(state.editProposal).toEqual({ issuer: 'https://issuer.test', scopes: ['records:read'] });
    expect(state.policy?.client).toEqual(result.policy.client);
    expect(servers.check).toHaveBeenCalledOnce();
    expect(servers.get).toHaveBeenCalledOnce();
  });

  test.each(['timeout', 'network_failure', 'unexpected_failure', 'provider_rejected', 'invalid_response', 'unsupported', 'resource_mismatch', 'issuer_mismatch', 'ambiguous_issuer', 'pkce_s256_required', 'authorization_code_required', 'code_response_required', 'client_auth_required', 'registration_unavailable', 'registration_contract_mismatch', 'scope_mismatch'] as const)('shows server outcome and specific %s guidance without replay', async (reason): Promise<void> => {
    const { state, servers } = new Harness();
    servers.check.mockResolvedValue(overviewFixture('changes_required', setupFixture({ status: 'failed', checked_at: '2026-01-01T00:00:00Z', reason, stage: 'discovery' })));
    await state.load('personal');
    await state.check();
    expect(state.outcome).toBe('changes_required');
    expect(state.message).not.toBe('');
    expect(servers.check).toHaveBeenCalledOnce();
  });

  test.each([new HttpError(409, '', null), new NetworkError(new Error('private'))])('conflict or uncertainty blocks publish and retry until refresh', async (error): Promise<void> => {
    const { state, servers, validation } = new Harness();
    state.reconcile(readyFixture());
    servers.check.mockRejectedValue(error);
    await state.check();
    await state.check();
    expect(servers.check).toHaveBeenCalledOnce();
    expect(state.requiresRefresh).toBe(true);
    expect(state.validated).toBe(false);
    expect(validation).toHaveBeenLastCalledWith('personal', false);
    expect(state.message).not.toContain('private');
    await state.refresh();
    expect(state.canCheck).toBe(true);
  });

  test.each(['detach', 'dispose'] as const)('%s fences late checks and releases the mutation lock', async (action): Promise<void> => {
    const { state, validation, lock } = new Harness();
    await state.load('personal');
    const pending = state.check();
    state[action]();
    await pending;
    expect(state.status).toBeNull();
    expect(validation).not.toHaveBeenCalledWith('personal', true);
    expect(lock.mock.calls).toEqual([[true], [false]]);
  });

  test('a new selection fences an obsolete access failure', async (): Promise<void> => {
    const { state, servers, denied } = new Harness();
    servers.get.mockRejectedValueOnce(new AuthenticationRequiredError());
    const obsolete = state.load('old');
    await state.load('personal');
    await obsolete;
    expect(denied).not.toHaveBeenCalled();
    expect(state.policy?.connector_id).toBe('personal');
  });

  test.each([new AuthenticationRequiredError(), new HttpError(401, '', null), new HttpError(403, '', null)])('access loss clears protected state and prevents further requests', async (error): Promise<void> => {
    const { state, servers, denied } = new Harness();
    servers.check.mockRejectedValue(error);
    await state.load('personal');
    await state.check();
    expect(state.status).toBeNull();
    expect(state.policy).toBeNull();
    expect(denied).toHaveBeenCalledOnce();
    await state.refresh();
    expect(servers.get).toHaveBeenCalledOnce();
  });
});
