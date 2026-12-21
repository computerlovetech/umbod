import { describe, expect, test, vi } from 'vitest';
import { AdminApi } from '../infrastructure/admin-api';
import { browserTransport } from '../infrastructure/transport';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration';
import { createFixture, policyFixture, serverFixture } from './fixtures.test-support';
import { discoveryFixture, overviewFixture, setupFixture } from './setup.test-support';

function harness(response: unknown = overviewFixture()): { api: AdminApi; request: ReturnType<typeof vi.fn<typeof fetch>> } {
  const request = vi.fn<typeof fetch>(async () => Response.json(response));
  const api = new AdminApi(browserTransport({ fetch: request, configuration: new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' }) }));
  return { api, request };
}

describe('personal OAuth overview and check', (): void => {
  test('reads once and checks only the saved setup revision', async (): Promise<void> => {
    const id = 'a b';
    const { api, request } = harness({ connector: { ...serverFixture(), connector_id: id }, policy: policyFixture(id), setup: { ...setupFixture(), connector_id: id }, outcome: 'required' });
    await api.personalServers.get(id);
    await api.personalServers.check(id, { expected_revision: 'setup-1' });
    expect(request.mock.calls.map(([path, init]) => [path, init?.method, init?.body])).toEqual([
      ['/api/admin/connectors/mcp/a%20b/personal-oauth', 'GET', undefined],
      ['/api/admin/connectors/mcp/a%20b/personal-oauth/check', 'POST', '{"expected_revision":"setup-1"}']
    ]);
  });

  test('validates outgoing bodies before network and never retries', async (): Promise<void> => {
    const { api, request } = harness();
    for (const body of [{ expected_revision: '' }, { expected_revision: 'a'.repeat(129) }, { expected_revision: 'r1', settings: {} }]) {
      await expect(api.personalServers.check('personal', body)).rejects.toMatchObject({ direction: 'outbound' });
    }
    expect(request).not.toHaveBeenCalled();
    request.mockRejectedValueOnce(new Error('provider-secret'));
    await expect(api.personalServers.check('personal', { expected_revision: 'r1' })).rejects.toThrow();
    expect(request).toHaveBeenCalledOnce();
  });

  test.each([
    { setup: { ...setupFixture(), connector_id: 'someone-else' } },
    { setup: { ...setupFixture(), policy_revision: 'stale' } },
    { policy: policyFixture('someone-else') },
    { setup: null },
    { outcome: 'unavailable' },
    { setup: { ...setupFixture(), state: { status: 'validated', checked_at: '2026-01-01T00:00:00Z', result: { kind: 'validated', discovery: discoveryFixture(), returned_scopes: [], scope_source: 'registration', client_secret: 'provider-secret' } } } },
    { setup: { ...setupFixture(), state: { status: 'failed', checked_at: '2026-01-01T00:00:00Z', stage: 'registration', reason: 'provider-secret' } } }
  ])('rejects mismatched ownership and unapproved provider data', async (changes): Promise<void> => {
    const { api } = harness({ ...overviewFixture(), ...changes });
    await expect(api.personalServers.check('personal', { expected_revision: 'r1' })).rejects.toMatchObject({ direction: 'inbound' });
  });

  test('accepts disabled OAuth with an accessible policy', async (): Promise<void> => {
    const response = { ...overviewFixture(), setup: null, outcome: 'unavailable' };
    const { api } = harness(response);
    expect(await api.personalServers.get('personal')).toEqual(response);
  });

  test('accepts a committed refresh receipt only on writes', async (): Promise<void> => {
    const response = { connector_id: 'personal', saved_revision: 'r2', outcome: 'refresh_required' };
    const { api } = harness(response);
    expect(await api.personalServers.create(createFixture())).toEqual(response);
    await expect(api.personalServers.get('personal')).rejects.toMatchObject({ direction: 'inbound' });
    await expect(api.personalServers.replacePolicy('other', { expected_revision: 'r1', settings: createFixture().configuration.oauth_configuration })).rejects.toMatchObject({ direction: 'inbound' });
  });

  test('accepts safe scope mismatch evidence and timestamp', async (): Promise<void> => {
    const response = overviewFixture('changes_required', setupFixture({ status: 'scope_mismatch', checked_at: '2026-01-01T00:00:00+00:00', result: { kind: 'scope_mismatch', discovery: discoveryFixture(), returned_scopes: ['records:read'], downstream_response: { kind: 'http_response', status_code: 201 } } }));
    const { api } = harness(response);
    expect(await api.personalServers.check('personal', { expected_revision: 'r1' })).toEqual(response);
  });
});
