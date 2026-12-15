import { setupCreateOptions } from '../mcp-setup-api.js';
import { type DownstreamMcpConnector } from '../downstream-mcp-connectors';
import type { ConnectorInventory } from '../connector-inventory';
import { SchemaValidationError, type Transport } from '../infrastructure/transport';
import type { PersonalServerAdministration } from './administration';
import { createPersonalServerSchema, personalServerSchema, policySchema, replacePolicySchema, type PersonalPolicy, type PersonalPolicyReplace, type PersonalServerCreate } from './domain/schemas';

export class PersonalServersRoute implements PersonalServerAdministration {
  constructor(private readonly transport: Transport, private readonly inventory: Pick<ConnectorInventory, 'get'>) {}
  private path(id: string): string { return `/admin/connectors/mcp/${encodeURIComponent(id)}`; }
  async get(id: string): Promise<DownstreamMcpConnector> {
    const server = personalServerSchema.safeParse(await this.inventory.get('downstream_mcp', id));
    if (!server.success) throw new SchemaValidationError('inbound', server.error.issues);
    return server.data;
  }
  async policy(id: string): Promise<PersonalPolicy> {
    await this.get(id);
    return this.transport.request({ method: 'GET', path: `${this.path(id)}/personal-oauth`, outputSchema: policySchema.refine((policy) => policy.connector_id === id) });
  }
  create(body: PersonalServerCreate, setupId?: string): Promise<DownstreamMcpConnector> {
    return this.transport.request({ method: 'POST', path: '/admin/connectors/mcp/personal-oauth', ...setupCreateOptions(setupId), body, inputSchema: createPersonalServerSchema, outputSchema: personalServerSchema.refine((server) => server.publication_status === 'unpublished') });
  }
  async replacePolicy(id: string, body: PersonalPolicyReplace): Promise<PersonalPolicy> {
    replacePolicySchema.parse(body);
    await this.get(id);
    return this.transport.request({ method: 'PUT', path: `${this.path(id)}/personal-oauth`, body, inputSchema: replacePolicySchema, outputSchema: policySchema.refine((policy) => policy.connector_id === id) });
  }
}
