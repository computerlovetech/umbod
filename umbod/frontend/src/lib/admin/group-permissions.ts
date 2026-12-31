import { z } from 'zod';
import { managedIconSchema, sdkGrantIdSchema } from './connectors.js';
import { exposureSchema } from './tool-exposure';
import { capabilityRefSchema, toWireCapability, type PermissionCapabilityRef } from './connector-grants';

type CapabilityKind = PermissionCapabilityRef['kind'];

const inventoryExposure = z.strictObject({
  revision: exposureSchema.shape.revision,
  default_mode: exposureSchema.shape.policy.shape.mode
});

const apiAssignableConnectorSchema = z.strictObject({
  connector_id: capabilityRefSchema.shape.connector_id,
  display_name: z.string(),
  icon_url: z.string(),
  exposure: inventoryExposure,
  direct_only: z.boolean()
}).refine(({ connector_id, icon_url }) => !isSdkGrant(connector_id) || !icon_url || managedIconSchema.safeParse(icon_url).success);

const apiAssignableCapabilitySchema = capabilityRefSchema.extend({
  display_name: z.string(),
  description: z.string()
});

export const apiAssignableTargetsResponseSchema = z.strictObject({
  connectors: z.array(apiAssignableConnectorSchema),
  capabilities: z.array(apiAssignableCapabilitySchema)
});

const permissionStatusSchema = z.enum(['enabled', 'disabled']);
const connectorPermissionUpdateSchema = z.strictObject({
  connector_id: capabilityRefSchema.shape.connector_id,
  permission_status: permissionStatusSchema
}).refine((change): boolean => change.permission_status === 'disabled' || !isSdkGrant(change.connector_id), {
  message: 'Managed connectors require individual tool grants'
});
const capabilityPermissionUpdateSchema = capabilityRefSchema.extend({
  permission_status: permissionStatusSchema
});

const groupExposureChange = z.strictObject({
  connector_id: z.string().min(1),
  mode: exposureSchema.shape.policy.shape.mode.or(z.literal('inherit')),
  expected_revision: z.int().nonnegative()
});

export type GroupExposureChange = z.infer<typeof groupExposureChange>;

export const patchConnectorPermissionsRequestSchema = z.strictObject({
  operation: z.literal('patch_connectors'),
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

type ConnectorChanges = z.infer<typeof patchConnectorPermissionsRequestSchema>;

export type GroupPermissionCapabilityRef = PermissionCapabilityRef;
export type GroupPermissionSet = {
  groupId: string;
  connectorIds: string[];
  capabilities: GroupPermissionCapabilityRef[];
};
export type GroupPermissionSnapshot = GroupPermissionSet & { groupInstance: string };
export type ConnectorCapability = {
  kind: CapabilityKind;
  key: string;
  label: string;
  description: string;
};
export type ConnectorPermissionTarget = {
  id: string;
  displayName: string;
  iconUrl: string;
  personal?: boolean;
  exposure: z.infer<typeof inventoryExposure>;
  directOnly: boolean;
  capabilities: ConnectorCapability[];
};

export function isSdkGrant(connectorId: string): boolean {
  return sdkGrantIdSchema.safeParse(connectorId).success;
}

export function capabilityPermissionId(capability: GroupPermissionCapabilityRef): string {
  return `${capability.connectorId}\u0000${capability.kind}\u0000${capability.key}`;
}

export function mapAssignableTargets(targets: z.infer<typeof apiAssignableTargetsResponseSchema>): ConnectorPermissionTarget[] {
  const capabilitiesByConnectorId = new Map<string, ConnectorCapability[]>();

  for (const capability of targets.capabilities) {
    const capabilities = capabilitiesByConnectorId.get(capability.connector_id) ?? [];
    capabilities.push({
      kind: capability.capability_kind,
      key: capability.capability_key,
      label: capability.display_name,
      description: capability.description
    });
    capabilitiesByConnectorId.set(capability.connector_id, capabilities);
  }

  return targets.connectors.map((connector) => ({
    id: connector.connector_id,
    displayName: connector.display_name,
    iconUrl: connector.icon_url,
    exposure: connector.exposure,
    directOnly: connector.direct_only,
    capabilities: capabilitiesByConnectorId.get(connector.connector_id) ?? []
  }));
}

export function connectorChanges(
  persisted: readonly string[], draft: ReadonlySet<string>
): ConnectorChanges['connectors'] {
  const saved = new Set(persisted);
  return [...new Set([...saved, ...draft])]
    .filter((id) => saved.has(id) !== draft.has(id))
    .sort()
    .map((id) => ({ connector_id: id, permission_status: draft.has(id) ? 'enabled' : 'disabled' }));
}

export function capabilityChanges(
  persisted: ReadonlyMap<string, PermissionCapabilityRef>, draft: ReadonlyMap<string, PermissionCapabilityRef>
): ConnectorChanges['capabilities'] {
  const changes = new Map<string, ConnectorChanges['capabilities'][number]>();
  for (const [id, ref] of persisted) {
    if (!draft.has(id)) changes.set(id, { ...toWireCapability(ref), permission_status: 'disabled' });
  }
  for (const [id, ref] of draft) {
    if (!persisted.has(id)) changes.set(id, { ...toWireCapability(ref), permission_status: 'enabled' });
  }
  return [...changes.entries()].sort(([a], [b]) => a < b ? -1 : 1).map(([, change]) => change);
}
