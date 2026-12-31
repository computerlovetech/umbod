import type { Transport } from './infrastructure/transport';
import { apiAssignableTargetsResponseSchema, mapAssignableTargets, type ConnectorPermissionTarget } from './group-permissions';

export class GroupPermissionsRoute {
  constructor(private readonly transport: Transport) {}

  async listAssignableTargets(): Promise<ConnectorPermissionTarget[]> {
    const response = await this.transport.request({
      method: 'GET',
      path: '/admin/permissions/assignable-targets',
      outputSchema: apiAssignableTargetsResponseSchema
    });
    return mapAssignableTargets(response);
  }
}
