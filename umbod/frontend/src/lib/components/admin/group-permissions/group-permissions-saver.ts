import type { ConnectorPermissionWriteResult, UpdateGroupPermissionsRequest } from '#lib/admin/group-permissions.js';
import { AdminApi } from '#lib/admin/infrastructure/admin-api.js';
import { browserRequest } from '#lib/admin/infrastructure/browser-request.js';
import { browserTransport } from '#lib/admin/infrastructure/transport.js';

export interface GroupPermissionsSaver {
  save(groupId: string, groupInstance: string, changes: UpdateGroupPermissionsRequest): Promise<ConnectorPermissionWriteResult>;
}

export class BrowserGroupPermissionsSaver implements GroupPermissionsSaver {
  async save(groupId: string, groupInstance: string, changes: UpdateGroupPermissionsRequest): Promise<ConnectorPermissionWriteResult> {
    const api = new AdminApi(browserTransport());
    return browserRequest(() => api.groupPermissions.permissions.patchConnectors(groupId, groupInstance, changes));
  }
}
