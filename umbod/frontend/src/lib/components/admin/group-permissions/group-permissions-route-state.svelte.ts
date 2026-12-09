import { resolve } from '$app/paths';
import type { ResolvedPathname } from '$app/types';
import { z } from 'zod';
import type { GroupPermissionsInitialTarget } from '#lib/admin/group-permissions.js';
import { accessPaths, permissionGroupHref, type GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import { matchedPathname } from '#lib/workspace/navigation.js';
import { hasAsciiControlCharacters } from '#lib/text-validation.js';

const targetValue = z.string().min(1).max(200).refine((value): boolean => !hasAsciiControlCharacters(value));
const targetSchema = z.object({ connectorId: targetValue, operationId: targetValue });

export class GroupPermissionsRouteState {
  constructor(private readonly location: () => URL) {}

  get activeTab(): GroupPermissionsTab {
    switch (matchedPathname(this.location().pathname)) {
      case accessPaths.filesystem: return 'filesystem';
      case accessPaths.skills: return 'skills';
      default: return 'connectors';
    }
  }

  get requestedGroupId(): string | null {
    return this.location().searchParams.get('group');
  }

  get description(): string {
    return 'Choose a group to review permissions.';
  }

  get initialTarget(): GroupPermissionsInitialTarget | null {
    if (this.activeTab !== 'connectors') return null;
    const query = this.location().searchParams;
    const result = targetSchema.safeParse({ connectorId: query.get('connector'), operationId: query.get('operation') });
    return result.success ? result.data : null;
  }

  get backHref(): ResolvedPathname | null {
    const target = this.initialTarget;
    return target ? resolve('/admin/openapi-connectors/[connectorId]', { connectorId: encodeURIComponent(target.connectorId) }) : null;
  }

  groupHref(id: string): ResolvedPathname {
    return permissionGroupHref(this.activeTab, this.location(), id);
  }
}
