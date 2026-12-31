import type { ZodType } from 'zod';
import { SchemaValidationError, type Transport } from './infrastructure/transport';
import { patchConnectorPermissionsRequestSchema } from './group-permissions';
import { skillGrantPatchSchema } from './skill-grants/domain/schemas';
import {
  groupPermissionTargetSchema,
  groupConnectorViewSchema,
  groupFilesystemViewSchema,
  groupSkillViewSchema,
  groupExposureViewSchema,
  groupFilesystemPatchSchema,
  groupExposurePatchSchema,
  type GroupTargetGrants,
  type GroupPermissionTarget,
  type GroupConnectorView,
  type GroupFilesystemView,
  type GroupSkillView,
  type GroupExposureView,
  type GroupConnectorPatch,
  type GroupFilesystemPatch,
  type GroupSkillPatch,
  type GroupExposurePatch,
  permissionTargetCatalogueSchema,
  permissionTargetSchema,
  type PermissionTargetCatalogue,
  replaceTargetFilesystemGrantsSchema,
  targetFilesystemGrantViewSchema,
  type ReplaceTargetFilesystemGrantsInput,
  type TargetFilesystemGrantView,
  replaceTargetExposureSchema,
  targetExposureViewSchema,
  type ReplaceTargetExposureInput,
  type TargetExposureView,
  replaceTargetConnectorGrantsSchema,
  replaceTargetSkillGrantsSchema,
  targetConnectorGrantViewSchema,
  targetSkillGrantViewSchema,
  type PermissionTarget,
  type PermissionTargets,
  type ReplaceTargetConnectorGrantsInput,
  type ReplaceTargetSkillGrantsInput,
  type TargetConnectorGrantView,
  type TargetSkillGrantView
} from './permission-targets';

type TargetView = { target: PermissionTarget };

type Resource = 'connector-grants' | 'filesystem-grants' | 'skill-grants' | 'tool-exposure';

function recipientForGroup(recipient: GroupPermissionTarget): GroupPermissionTarget {
  const parsed = groupPermissionTargetSchema.safeParse(recipient);
  if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
  return parsed.data;
}

function targetRoute(target: PermissionTarget, resource: Resource): {
  path: string;
  matches: (view: TargetView) => boolean;
} {
  const parsed = permissionTargetSchema.safeParse(target);
  if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
  const { kind, target_id } = parsed.data;
  return {
    path: `/admin/permissions/targets/${kind}/${target_id}/${resource}`,
    matches: (view): boolean => view.target.kind === kind && view.target.target_id === target_id
  };
}

export class PermissionTargetsRoute implements PermissionTargets, GroupTargetGrants {
  constructor(private readonly transport: Transport) {}

  private async get<View extends TargetView>(
    target: PermissionTarget, resource: Resource, schema: ZodType<View>, signal?: AbortSignal
  ): Promise<View> {
    const { path, matches } = targetRoute(target, resource);
    return this.transport.request({ method: 'GET', path, signal, outputSchema: schema.refine(matches) });
  }

  private async getGroup<View extends GroupPermissionTarget>(
    recipient: GroupPermissionTarget, resource: Resource, schema: ZodType<View>, signal?: AbortSignal
  ): Promise<View> {
    const { target, group_id } = recipientForGroup(recipient);
    return this.get(target, resource, schema.refine((view): boolean => view.group_id === group_id), signal);
  }

  private async patchGroup<Input>(
    recipient: GroupPermissionTarget, resource: Resource, input: Input, schema: ZodType<Input>, signal?: AbortSignal
  ): Promise<void> {
    const { path } = targetRoute(recipientForGroup(recipient).target, resource);
    return this.transport.request<void>({
      method: 'PATCH', path, signal, expectedStatus: 204, redirect: 'error',
      requestBody: { kind: 'json', value: input, schema }
    });
  }

  groupConnectors(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupConnectorView> {
    return this.getGroup(recipient, 'connector-grants', groupConnectorViewSchema, signal);
  }

  patchGroupConnectors(recipient: GroupPermissionTarget, input: GroupConnectorPatch, signal?: AbortSignal): Promise<void> {
    return this.patchGroup(recipient, 'connector-grants', input, patchConnectorPermissionsRequestSchema, signal);
  }

  groupFilesystem(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupFilesystemView> {
    return this.getGroup(recipient, 'filesystem-grants', groupFilesystemViewSchema, signal);
  }

  patchGroupFilesystem(recipient: GroupPermissionTarget, input: GroupFilesystemPatch, signal?: AbortSignal): Promise<void> {
    return this.patchGroup(recipient, 'filesystem-grants', input, groupFilesystemPatchSchema, signal);
  }

  groupSkills(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupSkillView> {
    return this.getGroup(recipient, 'skill-grants', groupSkillViewSchema, signal);
  }

  patchGroupSkill(recipient: GroupPermissionTarget, input: GroupSkillPatch, signal?: AbortSignal): Promise<void> {
    return this.patchGroup(recipient, 'skill-grants', input, skillGrantPatchSchema, signal);
  }

  groupExposure(recipient: GroupPermissionTarget, signal?: AbortSignal): Promise<GroupExposureView> {
    return this.getGroup(recipient, 'tool-exposure', groupExposureViewSchema, signal);
  }

  patchGroupExposure(recipient: GroupPermissionTarget, input: GroupExposurePatch, signal?: AbortSignal): Promise<void> {
    return this.patchGroup(recipient, 'tool-exposure', input, groupExposurePatchSchema, signal);
  }

  private async put<View extends TargetView, Input>(
    target: PermissionTarget, resource: Resource, schema: ZodType<View>, input: Input, inputSchema: ZodType<Input>
  ): Promise<View> {
    const { path, matches } = targetRoute(target, resource);
    return this.transport.request({
      method: 'PUT', path,
      requestBody: { kind: 'json', value: input, schema: inputSchema },
      outputSchema: schema.refine(matches)
    });
  }

  async catalogue(): Promise<PermissionTargetCatalogue> {
    return this.transport.request({
      method: 'GET',
      path: '/admin/permissions/targets',
      outputSchema: permissionTargetCatalogueSchema
    });
  }

  connectorGrants(target: PermissionTarget): Promise<TargetConnectorGrantView> {
    return this.get(target, 'connector-grants', targetConnectorGrantViewSchema);
  }

  replaceConnectorGrants(target: PermissionTarget, input: ReplaceTargetConnectorGrantsInput): Promise<TargetConnectorGrantView> {
    return this.put(target, 'connector-grants', targetConnectorGrantViewSchema, input, replaceTargetConnectorGrantsSchema);
  }

  toolExposure(target: PermissionTarget): Promise<TargetExposureView> {
    return this.get(target, 'tool-exposure', targetExposureViewSchema);
  }

  replaceToolExposure(target: PermissionTarget, input: ReplaceTargetExposureInput): Promise<TargetExposureView> {
    return this.put(target, 'tool-exposure', targetExposureViewSchema, input, replaceTargetExposureSchema);
  }

  filesystemGrants(target: PermissionTarget): Promise<TargetFilesystemGrantView> {
    return this.get(target, 'filesystem-grants', targetFilesystemGrantViewSchema);
  }

  replaceFilesystemGrants(target: PermissionTarget, input: ReplaceTargetFilesystemGrantsInput): Promise<TargetFilesystemGrantView> {
    return this.put(target, 'filesystem-grants', targetFilesystemGrantViewSchema, input, replaceTargetFilesystemGrantsSchema);
  }

  skillGrants(target: PermissionTarget): Promise<TargetSkillGrantView> {
    return this.get(target, 'skill-grants', targetSkillGrantViewSchema);
  }

  replaceSkillGrants(target: PermissionTarget, input: ReplaceTargetSkillGrantsInput): Promise<TargetSkillGrantView> {
    return this.put(target, 'skill-grants', targetSkillGrantViewSchema, input, replaceTargetSkillGrantsSchema);
  }
}
