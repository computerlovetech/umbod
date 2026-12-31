import { z } from 'zod';
import { capabilityRefSchema } from './connector-grants';
import { patchConnectorPermissionsRequestSchema } from './group-permissions';
import { grantGroupIdSchema } from './groups/domain/schemas';
import { groupSkillSchema, skillGrantPatchSchema } from './skill-grants/domain/schemas';
import { exposureSchema, internalProvider } from './tool-exposure';

const uuidHex = z.string().regex(/^[0-9a-f]{32}$/);
export const permissionTargetSchema = z.strictObject({
  kind: z.string().max(64).regex(/^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$/),
  target_id: uuidHex
});

const permissionDomain = z.strictObject({
  domain: z.enum(['connectors', 'filesystem', 'skills', 'tool_exposure']),
  requires_opt_in: z.boolean()
});
const permissionTargetPolicy = z.strictObject({
  kind: permissionTargetSchema.shape.kind,
  administration: z.enum(['group_instance', 'replacement']),
  domains: z.array(permissionDomain).min(1)
}).refine(({ kind, administration, domains }): boolean => {
  const groupInstance = administration === 'group_instance';
  const eligible = new Set(domains.map(({ domain }) => domain));
  return groupInstance === (kind === 'group')
    && eligible.size === domains.length
    && (!eligible.has('tool_exposure') || eligible.has('connectors'))
    && domains.every(({ domain, requires_opt_in }) =>
      !requires_opt_in || (!groupInstance && domain !== 'connectors')
    );
});
export const permissionTargetCatalogueSchema = z.strictObject({
  targets: z.array(permissionTargetPolicy).refine((targets): boolean =>
    new Set(targets.map(({ kind }) => kind)).size === targets.length
  )
});
export type PermissionTargetCatalogue = z.infer<typeof permissionTargetCatalogueSchema>;

const membership = z.strictObject({
  group_id: z.string().regex(/\S/),
  instance_id: uuidHex
});

function distinctMemberships(groups: z.infer<typeof membership>[]): boolean {
  return new Set(groups.map((group) => group.group_id)).size === groups.length
    && new Set(groups.map((group) => group.instance_id)).size === groups.length;
}

const capabilities = z.array(capabilityRefSchema).refine((refs): boolean =>
  new Set(refs.map((ref) => JSON.stringify(ref))).size === refs.length
);
export const targetConnectorGrantViewSchema = z.strictObject({
  target: permissionTargetSchema,
  revision: z.int().nonnegative(),
  direct: capabilities,
  inherited: z.array(membership.extend({ capabilities })).refine(distinctMemberships)
});
export const replaceTargetConnectorGrantsSchema = z.strictObject({
  expected_revision: z.int().nonnegative(),
  direct: capabilities
});

const namespaceId = z.guid().lowercase();
const assignment = z.strictObject({ namespace_id: namespaceId, access: z.enum(['read', 'read_write']) });
const level = z.enum(['none', ...assignment.shape.access.options]);
export type NamespaceLevel = z.infer<typeof level>;

export function effectiveAccess(enabled: boolean, direct: NamespaceLevel, inherited: readonly { access: Exclude<NamespaceLevel, 'none'> }[]): NamespaceLevel {
  if (!enabled) return 'none';
  if (direct === 'read_write' || inherited.some((source) => source.access === 'read_write')) return 'read_write';
  return direct === 'read' || inherited.length ? 'read' : 'none';
}

const namespace = z.strictObject({
  namespace_id: namespaceId,
  root_node_id: namespaceId,
  name: z.string().regex(/\S/),
  description: z.string(),
  direct: level,
  inherited: z.array(membership.extend({ access: assignment.shape.access })).refine(distinctMemberships),
  effective: level
});

function distinctNamespaces(rows: { namespace_id: string }[]): boolean {
  return new Set(rows.map((row) => row.namespace_id)).size === rows.length;
}

const item = groupSkillSchema.omit({ granted: true }).extend({
  source_id: z.guid().lowercase(),
  source_label: z.string().max(120).regex(/\S/),
  description: groupSkillSchema.shape.description.max(1024)
});
const skill = item.pick({ source_id: true, name: true });
export type TargetSkillRef = z.infer<typeof skill>;

function distinctSkills(refs: TargetSkillRef[]): boolean {
  return new Set(refs.map(({ source_id, name }) => `${source_id}:${name}`)).size === refs.length;
}

const skills = z.array(skill).refine(distinctSkills);
const etag = z.string().regex(/^[0-9a-f]{64}$/);
const activatedGrantView = z.strictObject({
  target: permissionTargetSchema,
  etag,
  enabled: z.boolean(),
  requires_opt_in: z.boolean(),
  can_edit: z.boolean()
}).refine(({ enabled, requires_opt_in }): boolean => enabled || requires_opt_in);

export const targetFilesystemGrantViewSchema = activatedGrantView.safeExtend({
  node_share_control: z.boolean(),
  node_shares_enabled: z.boolean(),
  namespaces: z.array(namespace).refine(distinctNamespaces)
}).refine(({ enabled, namespaces, node_share_control, node_shares_enabled }): boolean =>
  (node_share_control || node_shares_enabled)
  && new Set(namespaces.map((row) => row.root_node_id)).size === namespaces.length
  && namespaces.every((row) => row.effective === effectiveAccess(enabled, row.direct, row.inherited))
);
export const replaceTargetFilesystemGrantsSchema = z.strictObject({
  expected_etag: etag,
  enabled: z.boolean(),
  node_shares_enabled: z.boolean(),
  direct: z.array(assignment).refine(distinctNamespaces)
});
export type TargetFilesystemGrantView = z.infer<typeof targetFilesystemGrantViewSchema>;
export type ReplaceTargetFilesystemGrantsInput = z.infer<typeof replaceTargetFilesystemGrantsSchema>;

export const targetSkillGrantViewSchema = activatedGrantView.safeExtend({
  items: z.array(item).refine(distinctSkills),
  direct: skills,
  inherited: z.array(membership.extend({ skills })).refine(distinctMemberships),
  effective: skills
});
export const replaceTargetSkillGrantsSchema = z.strictObject({
  expected_etag: etag,
  enabled: z.boolean(),
  direct: skills
});

function precedesInCodePointOrder(left: string, right: string): boolean {
  let offset = 0;
  for (const character of left) {
    const a = left.codePointAt(offset);
    const b = right.codePointAt(offset);
    if (a !== b) return a !== undefined && b !== undefined && a < b;
    offset += character.length;
  }
  return offset < right.length;
}

function orderedUnique<K extends string>(key: K): (values: Record<K, string>[]) => boolean {
  return (values): boolean => values.every((value, index): boolean =>
    index === 0 || precedesInCodePointOrder(values[index - 1][key], value[key])
  );
}

const mode = exposureSchema.shape.policy.shape.mode;
const providerKey = z.string().regex(
  /^connector:(?:[^:\s*\p{Cc}]+|sdk:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/u
);
const exposureOverride = z.strictObject({ provider_key: providerKey, mode });
const exposureGroup = membership.extend({ mode, inherited_default: z.boolean() });
const exposureOperation = z.strictObject({
  operation: capabilityRefSchema.shape.capability_key,
  direct_grant: z.boolean(),
  groups: z.array(exposureGroup).refine(distinctMemberships)
    .refine(orderedUnique('group_id')),
  mode,
  source: z.enum(['enforced_direct', 'target', 'groups', 'default'])
});
const exposureProvider = z.strictObject({
  provider_key: providerKey,
  display_name: z.string().regex(/\S/),
  available: z.boolean(),
  direct_only: z.boolean(),
  default_mode: mode,
  operations: z.array(exposureOperation).refine(orderedUnique('operation'))
}).refine((provider): boolean => provider.available
  ? provider.operations.length > 0
  : provider.operations.length === 0 && provider.display_name === provider.provider_key
);

export const replaceTargetExposureSchema = z.strictObject({
  expected_etag: etag,
  enabled: z.boolean(),
  overrides: z.array(exposureOverride).refine((entries): boolean =>
    new Set(entries.map((entry) => entry.provider_key)).size === entries.length
  )
});
export const targetExposureViewSchema = activatedGrantView.safeExtend({
  overrides: z.array(exposureOverride).refine(orderedUnique('provider_key')),
  providers: z.array(exposureProvider).refine(orderedUnique('provider_key'))
}).refine(({ overrides, providers }): boolean => {
  const choices = new Set(overrides.map((choice) => choice.provider_key));
  const inventory = new Set(providers.map((provider) => provider.provider_key));
  return overrides.every((choice) => inventory.has(choice.provider_key))
    && providers.every((provider) => provider.available || choices.has(provider.provider_key));
});

export type ExposureOverride = z.infer<typeof exposureOverride>;
export type ExposureOperation = z.infer<typeof exposureOperation>;
export type TargetExposureView = z.infer<typeof targetExposureViewSchema>;
export type ReplaceTargetExposureInput = z.infer<typeof replaceTargetExposureSchema>;

export type PermissionTarget = z.infer<typeof permissionTargetSchema>;
export type TargetConnectorGrantView = z.infer<typeof targetConnectorGrantViewSchema>;
export type ReplaceTargetConnectorGrantsInput = z.infer<typeof replaceTargetConnectorGrantsSchema>;
export type TargetSkillGrantView = z.infer<typeof targetSkillGrantViewSchema>;
export type ReplaceTargetSkillGrantsInput = z.infer<typeof replaceTargetSkillGrantsSchema>;

export const groupPermissionTargetSchema = z.strictObject({
  target: permissionTargetSchema,
  group_id: grantGroupIdSchema
});

export const groupConnectorViewSchema = groupPermissionTargetSchema.extend({
  connectors: z.array(capabilityRefSchema.shape.connector_id).refine((ids): boolean => new Set(ids).size === ids.length),
  direct: capabilities
});

export const groupSkillViewSchema = groupPermissionTargetSchema.extend({
  can_edit: z.boolean(),
  items: z.array(groupSkillSchema).refine(distinctSkills)
});

const groupNamespace = namespace.omit({ inherited: true, effective: true }).extend({ revision: z.int().positive() });
const nodeAssignment = z.strictObject({
  resource: z.strictObject({
    kind: z.literal('filesystem_node'),
    node_id: z.guid(),
    issuer: z.string(),
    scope: z.enum(['node_only', 'recursive'])
  }),
  action: z.enum(['discover', 'read', 'write', 'delete', 'share'])
});
export const groupFilesystemViewSchema = groupPermissionTargetSchema.extend({
  can_edit: z.boolean(),
  namespaces: z.array(groupNamespace).refine(distinctNamespaces),
  nodes: z.array(nodeAssignment)
});
export const groupFilesystemPatchSchema = z.strictObject({
  operation: z.literal('set_namespace_access'),
  resource: z.strictObject({ kind: z.literal('filesystem_namespace'), namespace_id: namespaceId }),
  access: level,
  expected_revision: groupNamespace.shape.revision
});

const groupProvider = internalProvider.safeExtend({
  default_mode: mode,
  mode: mode.or(z.literal('inherit')),
  revision: z.int().nonnegative()
}).refine((provider): boolean => provider.modes.includes(provider.default_mode)
  && (provider.mode === 'inherit' || (provider.group_overrides && provider.modes.includes(provider.mode)))
);
export const groupExposureViewSchema = groupPermissionTargetSchema.extend({
  providers: z.array(groupProvider).refine((providers): boolean =>
    new Set(providers.map(({ key }) => key)).size === providers.length
  ),
  overrides: replaceTargetExposureSchema.shape.overrides
});
export const groupExposurePatchSchema = z.strictObject({
  provider_key: z.string().startsWith('internal:').refine((key): boolean =>
    internalProvider.shape.name.safeParse(key.slice('internal:'.length)).success
  ),
  expected_revision: groupProvider.shape.revision,
  mode: groupProvider.shape.mode
});

export type GroupPermissionTarget = z.infer<typeof groupPermissionTargetSchema>;
export type GroupConnectorView = z.infer<typeof groupConnectorViewSchema>;
export type GroupFilesystemView = z.infer<typeof groupFilesystemViewSchema>;
export type GroupSkillView = z.infer<typeof groupSkillViewSchema>;
export type GroupExposureView = z.infer<typeof groupExposureViewSchema>;
export type GroupConnectorPatch = z.infer<typeof patchConnectorPermissionsRequestSchema>;
export type GroupFilesystemPatch = z.infer<typeof groupFilesystemPatchSchema>;
export type GroupSkillPatch = z.infer<typeof skillGrantPatchSchema>;
export type GroupExposurePatch = z.infer<typeof groupExposurePatchSchema>;

export interface GroupTargetGrants {
  groupConnectors(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupConnectorView>;
  groupFilesystem(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupFilesystemView>;
  groupSkills(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupSkillView>;
  groupExposure(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupExposureView>;
  patchGroupConnectors(recipient: GroupPermissionTarget, input: GroupConnectorPatch, signal?: AbortSignal): Promise<void>;
  patchGroupFilesystem(recipient: GroupPermissionTarget, input: GroupFilesystemPatch, signal?: AbortSignal): Promise<void>;
  patchGroupSkill(recipient: GroupPermissionTarget, input: GroupSkillPatch, signal?: AbortSignal): Promise<void>;
  patchGroupExposure(recipient: GroupPermissionTarget, input: GroupExposurePatch, signal?: AbortSignal): Promise<void>;
}

export interface PermissionTargets {
  catalogue(): Promise<PermissionTargetCatalogue>;
  filesystemGrants(target: PermissionTarget): Promise<TargetFilesystemGrantView>;
  replaceFilesystemGrants(target: PermissionTarget, input: ReplaceTargetFilesystemGrantsInput): Promise<TargetFilesystemGrantView>;
  toolExposure(target: PermissionTarget): Promise<TargetExposureView>;
  replaceToolExposure(target: PermissionTarget, input: ReplaceTargetExposureInput): Promise<TargetExposureView>;
  connectorGrants(target: PermissionTarget): Promise<TargetConnectorGrantView>;
  replaceConnectorGrants(target: PermissionTarget, input: ReplaceTargetConnectorGrantsInput): Promise<TargetConnectorGrantView>;
  skillGrants(target: PermissionTarget): Promise<TargetSkillGrantView>;
  replaceSkillGrants(target: PermissionTarget, input: ReplaceTargetSkillGrantsInput): Promise<TargetSkillGrantView>;
}
