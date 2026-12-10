import { type BrowserOperations } from './contracts';

import { deletePermissionGroup, registerPermissionGroup } from '#lib/admin/group-permissions-api.js';

import { parseGroupIdFormValue } from '#lib/admin/group-permissions-forms.js';
export type {
  ConnectorCapability,
  ConnectorPermissionTarget,
  ConnectorTool,
  GroupPermissionCapabilityRef,
  GroupPermissionSet,
  GroupPermissionToolRef,
  GroupPermissionsActionResult,
  GroupPermissionsPageData
} from '#lib/admin/group-permissions.js';

export const groupPermissionsOperations: BrowserOperations = {
  registerPermissionGroup: async (api, data) => {
    const groupId = parseGroupIdFormValue((data).get('groupId'));

    if (groupId === null) {
      return { status: 'rejected', groupId: '', message: 'Group value is required' };
    }

    return registerPermissionGroup(api.groupPermissions, groupId);
  },

  deletePermissionGroup: async (api, data) => {
    const groupId = parseGroupIdFormValue((data).get('groupId'));

    if (groupId === null) {
      return { status: 'rejected', groupId: '', message: 'Group value is required' };
    }

    return deletePermissionGroup(api.groupPermissions, groupId);
  }
};
