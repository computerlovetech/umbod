import { z } from 'zod';
import { managedIconSchema, sdkGrantIdSchema } from './connectors.js';
import { exposureSchema, type Exposure } from './tool-exposure';
import { nullishOptional } from './infrastructure/schema';

const capabilityKindSchema = z.enum(['tool', 'prompt', 'resource', 'resource_template']);
type CapabilityKind = z.infer<typeof capabilityKindSchema>;

const filesystemGrantActionSchema = z.enum(['discover', 'read', 'write', 'delete', 'share']);
const apiGroupGrantSchema = z.union([
  z.strictObject({
    resource: z.strictObject({ kind: z.literal('connector'), connector_id: z.string() }),
    action: z.literal('access')
  }),
  z.strictObject({
    resource: z.strictObject({
      kind: z.literal('connector_capability'),
      connector_id: z.string(),
      capability_kind: capabilityKindSchema,
      capability_key: z.string()
    }),
    action: z.literal('use')
  }),
  z.strictObject({
    resource: z.strictObject({
      kind: z.literal('skill'),
      source_id: z.guid(),
      name: z.string().max(64).regex(/^[a-z0-9]+(-[a-z0-9]+)*$/)
    }),
    action: z.literal('use')
  }),
  z.strictObject({
    resource: z.strictObject({
      kind: z.literal('filesystem_node'),
      node_id: z.guid(),
      issuer: z.string(),
      scope: z.enum(['node_only', 'recursive'])
    }),
    action: filesystemGrantActionSchema
  }),
  z.strictObject({
    resource: z.strictObject({
      kind: z.literal('filesystem_namespace'),
      namespace_id: z.guid(),
      root_node_id: z.guid(),
      issuer: z.string(),
      scope: z.literal('recursive')
    }),
    action: filesystemGrantActionSchema
  })
]);

const apiGroupGrantAssignmentsSchema = z.strictObject({
  group_id: z.string(),
  resource_kind: z.literal('all'),
  grants: z.array(apiGroupGrantSchema)
});

const apiAssignableConnectorSchema = z.object({
  connector_id: z.string(),
  display_name: z.string(),
  description: nullishOptional(z.string()),
  icon_url: nullishOptional(z.string()),
  exposure: exposureSchema,
  direct_only: z.boolean()
}).refine(({ connector_id, icon_url }) => !isSdkGrant(connector_id) || !icon_url || managedIconSchema.safeParse(icon_url).success);

const apiAssignableCapabilitySchema = z.object({
  connector_id: z.string(),
  capability_kind: capabilityKindSchema,
  capability_key: z.string(),
  display_name: z.string(),
  description: nullishOptional(z.string())
});

export const apiAssignableTargetsResponseSchema = z.object({
  connectors: z.array(apiAssignableConnectorSchema),
  capabilities: z.array(apiAssignableCapabilitySchema)
});

const permissionStatusSchema = z.enum(['enabled', 'disabled']);
const connectorPermissionUpdateSchema = z.strictObject({
  connector_id: z.string().trim().min(1),
  permission_status: permissionStatusSchema
}).refine((change): boolean => change.permission_status === 'disabled' || !isSdkGrant(change.connector_id), {
  message: 'Managed connectors require individual tool grants'
});
const capabilityPermissionUpdateSchema = z.strictObject({
  connector_id: z.string().trim().min(1),
  capability_kind: capabilityKindSchema,
  capability_key: z.string().trim().min(1),
  permission_status: permissionStatusSchema
});

const groupExposureChange = z.strictObject({
  connector_id: z.string().min(1),
  mode: exposureSchema.shape.policy.shape.mode.or(z.literal('inherit')),
  expected_revision: z.int().nonnegative()
});

export type GroupExposureChange = z.infer<typeof groupExposureChange>;

const updateGroupPermissionsRequestSchema = z.strictObject({
  connectors: z.array(connectorPermissionUpdateSchema).default([]),
  capabilities: z.array(capabilityPermissionUpdateSchema).default([]),
  exposures: z.array(groupExposureChange).optional()
}).superRefine((request, context) => {
  const exposureIds = request.exposures?.map((change) => change.connector_id) ?? [];
  if (new Set(exposureIds).size !== exposureIds.length) {
    context.addIssue({ code: 'custom', message: 'Exposure targets must be unique' });
  }
  if (!exposureIds.length && request.connectors.length === 0 && request.capabilities.length === 0) {
    context.addIssue({ code: 'custom', message: 'At least one permission change is required' });
  }
  const connectorIds = request.connectors.map((connector) => connector.connector_id);
  if (new Set(connectorIds).size !== connectorIds.length) {
    context.addIssue({ code: 'custom', message: 'Connector permission targets must be unique' });
  }
  const capabilityIds = request.capabilities.map(
    (capability) => `${capability.connector_id}\u0000${capability.capability_kind}\u0000${capability.capability_key}`
  );
  if (new Set(capabilityIds).size !== capabilityIds.length) {
    context.addIssue({ code: 'custom', message: 'Capability permission targets must be unique' });
  }
});

export const patchConnectorPermissionsRequestSchema = updateGroupPermissionsRequestSchema.safeExtend({
  operation: z.literal('patch_connectors')
});

export const groupGrantSnapshotResponseSchema = z.object({
  body: apiGroupGrantAssignmentsSchema,
  headers: z.object({ 'Group-Instance': z.string().nullable() })
});

export const groupPatchConflictSchema = z.object({
  detail: z.object({ code: z.enum(['group_instance_changed', 'tool_exposure_revision_conflict']) })
});

type ApiGroupGrantAssignments = z.infer<typeof apiGroupGrantAssignmentsSchema>;
export type ApiAssignableTargetsResponse = z.infer<typeof apiAssignableTargetsResponseSchema>;
export type UpdateGroupPermissionsRequest = z.infer<typeof updateGroupPermissionsRequestSchema>;

export type GroupPermissionCapabilityRef = {
  connectorId: string;
  kind: CapabilityKind;
  key: string;
};
export type GroupPermissionSummary = {
  groupId: string;
  label: string;
  description: string;
  revision: number;
};
export type GroupPermissionSet = {
  groupId: string;
  connectorIds: string[];
  capabilities: GroupPermissionCapabilityRef[];
};
export type GroupPermissionSnapshot = GroupPermissionSet & { groupInstance?: string };
export type ConnectorPermissionWriteResult = 'saved' | z.infer<typeof groupPatchConflictSchema>['detail']['code'];
export type ConnectorCapability = {
  kind: CapabilityKind;
  key: string;
  label: string;
  description: string;
};
export type ConnectorPermissionTarget = {
  id: string;
  displayName: string;
  description: string;
  iconUrl?: string | undefined;
  personal?: boolean;
  exposure?: Exposure;
  directOnly?: boolean;
  capabilities: ConnectorCapability[];
};

export type GroupPermissionsPageData = {
  status: 'ready';
  groups: GroupPermissionSummary[];
  preloadedGroup: GroupPermissionSnapshot | null;
  assignableTargets: ConnectorPermissionTarget[];
  exactMatchGuidance: string;
};

export type GroupPermissionsActionResult =
  | { status: 'registered'; groupId: string }
  | { status: 'rejected'; groupId: string; message: string }
  | { status: 'failed'; groupId: string; message: string };

export const exactMatchGuidance =
  'JWT group values must exactly match the configured group value, including case and punctuation.';

export function isSdkGrant(connectorId: string): boolean {
  return sdkGrantIdSchema.safeParse(connectorId).success;
}

export function capabilityPermissionId(capability: GroupPermissionCapabilityRef): string {
  return `${capability.connectorId}\u0000${capability.kind}\u0000${capability.key}`;
}

export function mapGroupPermissionSummary(group: import('./groups/domain/schemas').CatalogueGroup): GroupPermissionSummary {
  return { groupId: group.group_id, label: group.label, description: group.description, revision: group.revision };
}

export function mapGroupPermissionSet(assignments: ApiGroupGrantAssignments): GroupPermissionSet {
  const connectorIds: string[] = [];
  const capabilities: GroupPermissionCapabilityRef[] = [];

  for (const { resource } of assignments.grants) {
    switch (resource.kind) {
      case 'connector':
        connectorIds.push(resource.connector_id);
        break;
      case 'connector_capability':
        capabilities.push({
          connectorId: resource.connector_id,
          kind: resource.capability_kind,
          key: resource.capability_key
        });
        break;
    }
  }

  return { groupId: assignments.group_id, connectorIds, capabilities };
}

export function mapAssignableTargets(targets: ApiAssignableTargetsResponse): ConnectorPermissionTarget[] {
  const capabilitiesByConnectorId = new Map<string, ConnectorCapability[]>();

  for (const capability of targets.capabilities) {
    const capabilities = capabilitiesByConnectorId.get(capability.connector_id) ?? [];
    capabilities.push({
      kind: capability.capability_kind,
      key: capability.capability_key,
      label: capability.display_name,
      description: capability.description ?? ''
    });
    capabilitiesByConnectorId.set(capability.connector_id, capabilities);
  }

  return targets.connectors.map((connector) => ({
    id: connector.connector_id,
    displayName: connector.display_name,
    description: connector.description ?? '',
    iconUrl: connector.icon_url,
    exposure: connector.exposure,
    directOnly: connector.direct_only,
    capabilities: capabilitiesByConnectorId.get(connector.connector_id) ?? []
  }));
}

export function permissionSetDifference(
  persisted: GroupPermissionSet,
  draft: GroupPermissionSet
): UpdateGroupPermissionsRequest {
  const persistedConnectors = new Set(persisted.connectorIds);
  const draftConnectors = new Set(draft.connectorIds);
  const persistedCapabilities = new Set(persisted.capabilities.map(capabilityPermissionId));
  const draftCapabilities = new Set(draft.capabilities.map(capabilityPermissionId));
  const connectors = [...new Set([...persistedConnectors, ...draftConnectors])]
    .sort()
    .filter((connectorId) => persistedConnectors.has(connectorId) !== draftConnectors.has(connectorId))
    .map((connectorId) => ({
      connector_id: connectorId,
      permission_status: draftConnectors.has(connectorId) ? 'enabled' as const : 'disabled' as const
    }));
  const capabilities = [...new Set([...persistedCapabilities, ...draftCapabilities])]
    .sort()
    .filter((capabilityId) => persistedCapabilities.has(capabilityId) !== draftCapabilities.has(capabilityId))
    .map((capabilityId) => {
      const [connectorId, capabilityKind, capabilityKey] = capabilityId.split('\u0000') as [
        string,
        CapabilityKind,
        string
      ];
      return {
        connector_id: connectorId,
        capability_kind: capabilityKind,
        capability_key: capabilityKey,
        permission_status: draftCapabilities.has(capabilityId) ? 'enabled' as const : 'disabled' as const
      };
    });
  return { connectors, capabilities };
}
