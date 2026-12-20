import { SchemaValidationError, type Transport, type TransportRequest } from '../infrastructure/transport.js';
import {
  approveSetupSchema, cancelSetupSchema, setupIdSchema, setupStatusSchema,
  type ApproveSetup, type SetupStatus
} from './domain/setup-schemas.js';
import type { SkillSourceSetups } from './setup-port.js';

export class SkillSourceSetupsRoute implements SkillSourceSetups {
  constructor(private readonly transport: Transport) {}

  status(id: string, signal: AbortSignal): Promise<SetupStatus> {
    return this.request(id, signal, '', { kind: 'absent' });
  }

  approve(id: string, command: ApproveSetup, signal: AbortSignal): Promise<SetupStatus> {
    return this.request(id, signal, '/approve', { kind: 'json', schema: approveSetupSchema, value: command });
  }

  cancel(id: string, signal: AbortSignal): Promise<SetupStatus> {
    return this.request(id, signal, '/cancel', { kind: 'json', schema: cancelSetupSchema, value: {} });
  }

  private async request(
    id: string, signal: AbortSignal, action: '' | '/approve' | '/cancel',
    requestBody: TransportRequest<SetupStatus>['requestBody']
  ): Promise<SetupStatus> {
    const parsed = setupIdSchema.safeParse(id);
    if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
    return this.transport.request({
      method: action ? 'POST' : 'GET', path: `/admin/skill-source-setups/${parsed.data}${action}`,
      requestBody, signal, privateSameOrigin: true, expectedStatus: 200,
      outputSchema: setupStatusSchema.refine((value) => value.setup_id === id.toLowerCase())
    });
  }
}
