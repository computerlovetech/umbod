import type { GroupPermissionTarget, GroupTargetGrants } from '#lib/admin/permission-targets.js';
import { fromWireCapability } from '#lib/admin/connector-grants.js';
import type { ConnectorPermissionTarget, GroupPermissionSnapshot } from '#lib/admin/group-permissions.js';
import { browserRequest } from '#lib/admin/infrastructure/browser-request.js';
import { AdminApi } from '#lib/admin/infrastructure/admin-api.js';
import { browserTransport } from '#lib/admin/infrastructure/transport.js';

export type ConnectorPresentationSummary = {
  id: string;
  displayName: string;
  publicationStatus: 'published' | 'unpublished';
};

export type ConnectorInventory = {
  targets: ConnectorPermissionTarget[];
  summaries: ConnectorPresentationSummary[];
};

export interface GroupPermissionsLoader {
  loadConnectorInventory(signal?: AbortSignal): Promise<ConnectorInventory>;
  loadGroup(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupPermissionSnapshot>;
  loadAssignableTargets(signal?: AbortSignal): Promise<ConnectorPermissionTarget[]>;
}

export class BrowserGroupPermissionsLoader implements GroupPermissionsLoader {
  constructor(private readonly grants: Pick<GroupTargetGrants, 'groupConnectors'>) {}

  async loadGroup(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupPermissionSnapshot> {
    const view = await this.grants.groupConnectors(recipient, signal);
    return {
      groupId: view.group_id, groupInstance: view.target.target_id,
      connectorIds: view.connectors, capabilities: view.direct.map(fromWireCapability)
    };
  }

  loadAssignableTargets(signal?: AbortSignal): Promise<ConnectorPermissionTarget[]> {
    return browserRequest(() => this.api(signal).groupPermissions.listAssignableTargets());
  }

  async loadConnectorInventory(signal?: AbortSignal): Promise<ConnectorInventory> {
    const api = this.api(signal);
    const [targets, inventory] = await browserRequest(() => Promise.all([
      api.groupPermissions.listAssignableTargets(),
      api.inventory.listKind('downstream_mcp')
    ]));
    const personal = new Set(inventory.connectors.filter((item) => item.authorization_mode === 'personal').map((item) => item.connector_id));
    return {
      targets: targets.map((target) => ({ ...target, personal: personal.has(target.id) })),
      summaries: inventory.connectors.map((connector) => ({
        id: connector.connector_id,
        displayName: connector.display_name,
        publicationStatus: connector.publication_status
      }))
    };
  }

  private api(signal?: AbortSignal): AdminApi {
    const transport = browserTransport();
    return new AdminApi({ request: (options) => transport.request({ ...options, signal }) });
  }
}
