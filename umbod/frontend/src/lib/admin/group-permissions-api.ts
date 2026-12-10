import { GroupsRoute } from './groups/http-route';
import type { GroupCatalogue } from './groups/port';
import { groupInstanceHeaderSchema, HttpError, type Transport } from './infrastructure/transport';
import {
  apiAssignableTargetsResponseSchema,
  exactMatchGuidance,
  groupGrantSnapshotResponseSchema,
  groupInstanceChangedErrorSchema,
  mapAssignableTargets,
  mapGroupPermissionSet,
  mapGroupPermissionSummary,
  patchConnectorPermissionsRequestSchema,
  type ConnectorPermissionWriteResult,
  type GroupPermissionSnapshot,
  type GroupPermissionsActionResult,
  type GroupPermissionsPageData,
  type UpdateGroupPermissionsRequest
} from './group-permissions';

const groupGrantsPath = '/admin/permissions/group-grants';
const assignableTargetsPath = '/admin/permissions/assignable-targets';

function groupPath(groupId: string): string {
  return `${groupGrantsPath}?group_id=${encodeURIComponent(groupId)}`;
}

export class GroupPermissionsRoute {
  constructor(private readonly transport: Transport, private readonly groups: GroupCatalogue) {}

  async list() {
    return (await this.groups.list()).filter((group) => group.group_id.trim().length > 0).map(mapGroupPermissionSummary);
  }

  async get(groupId: string): Promise<GroupPermissionSnapshot> {
    const response = await this.transport.request({
      method: 'GET',
      path: groupPath(groupId),
      responseBody: { kind: 'json-with-headers', headers: ['Group-Instance'] },
      outputSchema: groupGrantSnapshotResponseSchema
    });
    const permissions = mapGroupPermissionSet(response.body);
    const groupInstance = groupInstanceHeaderSchema.safeParse(response.headers['Group-Instance']);
    return groupInstance.success ? { ...permissions, groupInstance: groupInstance.data } : permissions;
  }

  async listAssignableTargets() {
    const response = await this.transport.request({ method: 'GET', path: assignableTargetsPath, outputSchema: apiAssignableTargetsResponseSchema });
    return mapAssignableTargets(response);
  }

  register(groupId: string): Promise<void> {
    return this.groups.register(groupId);
  }

  delete(groupId: string): Promise<void> {
    return this.groups.delete(groupId);
  }

  async patchConnectors(groupId: string, groupInstance: string, changes: UpdateGroupPermissionsRequest): Promise<ConnectorPermissionWriteResult> {
    try {
      await this.transport.request<void>({
        method: 'PATCH',
        path: groupPath(groupId),
        conditionalHeaders: { 'Group-Instance': groupInstance },
        body: { ...changes, operation: 'patch_connectors' },
        inputSchema: patchConnectorPermissionsRequestSchema,
        expectedStatus: 204,
        redirect: 'error'
      });
      return 'saved';
    } catch (error) {
      if (error instanceof HttpError && error.status === 409 && groupInstanceChangedErrorSchema.safeParse(error.body).success) {
        return 'group_instance_changed';
      }
      throw error;
    }
  }
}

export class GroupPermissionsApi {
  readonly permissions: GroupPermissionsRoute;

  readonly groups: GroupCatalogue;

  constructor(transport: Transport, groups: GroupCatalogue = new GroupsRoute(transport)) {
    this.groups = groups;
    this.permissions = new GroupPermissionsRoute(transport, groups);
  }
}

export async function loadGroupPermissions(api: GroupPermissionsApi): Promise<GroupPermissionsPageData> {
  const groups = await api.permissions.list();
  const selectedGroup = groups[0];

  if (selectedGroup === undefined) {
    return {
      status: 'ready',
      groups,
      preloadedGroup: null,
      assignableTargets: [],
      exactMatchGuidance,
      initialTarget: null,
      originHref: null
    };
  }

  const [preloadedGroup, assignableTargets] = await Promise.all([
    api.permissions.get(selectedGroup.groupId),
    api.permissions.listAssignableTargets()
  ]);

  return {
    status: 'ready',
    groups,
    preloadedGroup,
    assignableTargets,
    exactMatchGuidance,
    initialTarget: null,
    originHref: null
  };
}

export async function registerPermissionGroup(api: GroupPermissionsApi, groupId: string): Promise<GroupPermissionsActionResult> {
  try {
    await api.permissions.register(groupId);
    return { status: 'registered', groupId };
  } catch (error) {
    return rejectableActionResult(error, groupId, [400, 409], 'Permission group could not be registered');
  }
}

export async function deletePermissionGroup(api: GroupPermissionsApi, groupId: string): Promise<GroupPermissionsActionResult> {
  try {
    await api.permissions.delete(groupId);
    return { status: 'deleted', groupId };
  } catch (error) {
    return rejectableActionResult(error, groupId, [400, 409], 'Permission group could not be deleted');
  }
}

function rejectableActionResult(
  error: unknown,
  groupId: string,
  rejectStatuses: number[],
  fallback: string
): GroupPermissionsActionResult {
  if (error instanceof HttpError) {
    const message = permissionChangeErrorMessage(error, fallback);
    return rejectStatuses.includes(error.status) ? { status: 'rejected', groupId, message } : { status: 'failed', groupId, message };
  }
  throw error;
}

function permissionChangeErrorMessage(error: HttpError, fallback: string): string {
  const body = error.body as { message?: string; detail?: string } | null;
  return body?.message ?? body?.detail ?? fallback;
}
