import type { DownstreamMcpConnector } from '../downstream-mcp-connectors';
import { HttpError } from '../infrastructure/transport';
import type { PersonalServerAdministration } from './administration';
import { createPersonalServerSchema, personalServerSchema, policySchema, replacePolicySchema, type PersonalPolicy, type PersonalPolicyReplace, type PersonalServerCreate, type PersonalSettings } from './domain/schemas';

import { setupRequestSchema, overviewSchema, type PersonalOverview, type SetupRequest } from './domain/setup';
import { overviewFixture, readyFixture } from './setup.test-support';

function projectClient(client: PersonalSettings['client']): PersonalPolicy['client'] {
  if (client.kind !== 'preconfigured_confidential') return { ...client };
  return { kind: client.kind, issuer_url: client.issuer_url, client_id: client.client_id, token_endpoint_auth_method: client.token_endpoint_auth_method, client_secret_configured: true };
}

export class InMemoryPersonalServers implements PersonalServerAdministration {
  private servers = new Map<string, DownstreamMcpConnector>();
  private policies = new Map<string, PersonalPolicy>();
  constructor(servers: DownstreamMcpConnector[] = [], policies: PersonalPolicy[] = []) {
    servers.forEach((server) => this.servers.set(server.connector_id, personalServerSchema.parse(server)));
    policies.forEach((policy) => this.policies.set(policy.connector_id, policySchema.parse(policy)));
  }
  private readonly receipts = new Map<string, PersonalOverview>();
  nextCheck = readyFixture();
  private snapshot(id: string, receipt: PersonalOverview): PersonalOverview {
    const connector = this.servers.get(id);
    const policy = this.policies.get(id);
    if (!connector || !policy) throw new HttpError(404, '', null);
    const setup = receipt.setup && { ...receipt.setup, connector_id: id, policy_revision: policy.revision };
    return overviewSchema.parse({ connector, policy, setup, outcome: receipt.outcome });
  }
  async get(id: string): Promise<PersonalOverview> {
    return Promise.resolve(this.snapshot(id, this.receipts.get(id) ?? overviewFixture()));
  }
  private checked(id: string): PersonalOverview {
    const result = this.snapshot(id, this.nextCheck);
    if (result.setup) result.setup.revision = crypto.randomUUID();
    this.receipts.set(id, result);
    return structuredClone(result);
  }
  async check(id: string, input: SetupRequest): Promise<PersonalOverview> {
    const request = await setupRequestSchema.parseAsync(input);
    const current = this.receipts.get(id) ?? overviewFixture();
    if (request.expected_revision !== current.setup?.revision) throw new HttpError(409, '', null);
    return this.checked(id);
  }
  async create(input: PersonalServerCreate): Promise<PersonalOverview> {
    const parsed = await createPersonalServerSchema.parseAsync(input);
    const id = parsed.metadata.public_path.slice('/mcp/proxies/'.length);
    if (this.servers.has(id)) throw new HttpError(409, '', { detail: { code: 'connector_conflict' } });
    const server = personalServerSchema.parse({ ...parsed.metadata, connector_id: id, icon_url: '', base_capability_description: parsed.metadata.capability_description, effective_capability_description: parsed.metadata.capability_description, capability_description_override: { state: 'system', revision: 0 }, endpoint_url: parsed.configuration.endpoint_url, public_url: `https://umbod.test${parsed.metadata.public_path}`, auth_mode: 'oauth', authorization_mode: 'personal', header_type: 'bearer', custom_header_name: null, credential_configured: false, publication_status: 'unpublished', health: { status: 'unknown', checked_at: null, reason: null } });
    this.servers.set(id, server);
    this.policies.set(id, { connector_id: id, revision: crypto.randomUUID(), requested_scopes: parsed.configuration.oauth_configuration.requested_scopes, client: projectClient(parsed.configuration.oauth_configuration.client) });
    return this.checked(id);
  }
  async replacePolicy(id: string, input: PersonalPolicyReplace): Promise<PersonalOverview> {
    const parsed = await replacePolicySchema.parseAsync(input);
    const server = this.servers.get(id);
    const current = this.policies.get(id);
    if (!server || !current) throw new HttpError(404, '', null);
    if (current.revision !== parsed.expected_revision) throw new HttpError(409, '', { detail: { code: 'personal_oauth_configuration_conflict' } });
    const client = projectClient(parsed.settings.client);
    const unchanged = client.kind !== 'preconfigured_confidential' && JSON.stringify({ requested_scopes: current.requested_scopes, client: current.client }) === JSON.stringify({ requested_scopes: parsed.settings.requested_scopes, client });
    const next = { connector_id: id, revision: unchanged ? current.revision : crypto.randomUUID(), requested_scopes: parsed.settings.requested_scopes, client };
    this.policies.set(id, next);
    if (!unchanged) this.servers.set(id, { ...server, publication_status: 'unpublished' });
    return this.checked(id);
  }
}
