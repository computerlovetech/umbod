import { setupCreateOptions } from '../mcp-setup-api.js';
import type { Transport } from '../infrastructure/transport';
import type { PersonalServerAdministration } from './administration';
import { createPersonalServerSchema, replacePolicySchema, type PersonalPolicyReplace, type PersonalServerCreate } from './domain/schemas';
import { overviewSchema, saveResultSchema, setupRequestSchema, type PersonalOverview, type PersonalSaveResult, type SetupRequest } from './domain/setup';

export class PersonalServersRoute implements PersonalServerAdministration {
  constructor(private readonly transport: Transport) {}
  private path(id: string): string { return `/admin/connectors/mcp/${encodeURIComponent(id)}/personal-oauth`; }
  get = (id: string): Promise<PersonalOverview> => {
    return this.transport.request({ method: 'GET', path: this.path(id), outputSchema: overviewSchema.refine(({ connector }) => connector.connector_id === id) });
  };
  check = (id: string, body: SetupRequest): Promise<PersonalOverview> => {
    return this.transport.request({ method: 'POST', path: `${this.path(id)}/check`, body, inputSchema: setupRequestSchema, outputSchema: overviewSchema.refine(({ connector }) => connector.connector_id === id) });
  };
  create = (body: PersonalServerCreate, setupId?: string): Promise<PersonalSaveResult> => {
    return this.transport.request({ method: 'POST', path: '/admin/connectors/mcp/personal-oauth', ...setupCreateOptions(setupId), body, inputSchema: createPersonalServerSchema, outputSchema: saveResultSchema.refine((result) => result.outcome === 'refresh_required' || result.connector.publication_status === 'unpublished') });
  };
  replacePolicy = (id: string, body: PersonalPolicyReplace): Promise<PersonalSaveResult> => {
    return this.transport.request({ method: 'PUT', path: this.path(id), body, inputSchema: replacePolicySchema, outputSchema: saveResultSchema.refine((result) => (result.outcome === 'refresh_required' ? result.connector_id : result.connector.connector_id) === id) });
  };
}
