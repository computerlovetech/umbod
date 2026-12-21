import { serverFixture, policyFixture } from './fixtures.test-support';
import { setupStatusSchema, type SetupDiscovery, type PersonalOverview, type SetupStatus } from './domain/setup';

export function discoveryFixture(): SetupDiscovery {
  return { issuer_url: 'https://issuer.test', redirect_uri: 'https://umbod.test/oauth/callback', available_scopes: ['records:read', 'records:write'], registration_mode: 'dynamic_public' };
}

export function setupFixture(state: SetupStatus['state'] = { status: 'required' }): SetupStatus {
  return setupStatusSchema.parse({ connector_id: 'personal', revision: 'setup-1', policy_revision: 'r1', redirect_uri: 'https://umbod.test/oauth/callback', state });
}

export function overviewFixture(outcome: Exclude<PersonalOverview['outcome'], 'unavailable'> = 'required', setup: SetupStatus = setupFixture()): PersonalOverview {
  return { connector: serverFixture(), policy: policyFixture(), setup, outcome };
}

export function readyFixture(): PersonalOverview {
  return overviewFixture('ready', setupFixture({ status: 'validated', checked_at: '2026-01-01T00:00:00Z', result: { kind: 'validated', discovery: discoveryFixture(), returned_scopes: [], scope_source: 'not_checked' } }));
}
