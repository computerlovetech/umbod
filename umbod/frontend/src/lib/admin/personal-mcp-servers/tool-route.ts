import type { Transport } from '../infrastructure/transport';
import { personalToolChangesSchema, personalToolPolicySchema, type PersonalToolChanges, type PersonalToolPolicy } from './domain/tools';
import type { PersonalToolAdministration } from './tool-administration';

export class PersonalToolRoute implements PersonalToolAdministration {
  constructor(private readonly transport: Transport) {}

  private target(id: string): { path: string; outputSchema: typeof personalToolPolicySchema } {
    return {
      path: `/admin/connectors/mcp/${encodeURIComponent(id)}/personal-tools`,
      outputSchema: personalToolPolicySchema.refine((policy) => policy.connector_id === id)
    };
  }

  get(id: string): Promise<PersonalToolPolicy> {
    return this.transport.request({ method: 'GET', ...this.target(id) });
  }

  update(id: string, body: PersonalToolChanges): Promise<PersonalToolPolicy> {
    return this.transport.request({ method: 'PUT', ...this.target(id), body, inputSchema: personalToolChangesSchema });
  }
}
