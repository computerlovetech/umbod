import type { ResolvedPathname } from '$app/types';
import { accessPaths, permissionGroupHref, type GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import { matchedPathname } from '#lib/workspace/navigation.js';

export class GroupPermissionsRouteState {
  constructor(private readonly location: () => URL) {}

  get activeTab(): GroupPermissionsTab {
    switch (matchedPathname(this.location().pathname)) {
      case accessPaths.filesystem: return 'filesystem';
      case accessPaths['tool-exposure']: return 'tool-exposure';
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

  navigationDecision(exposure: { saving: boolean; dirty: boolean } | undefined, routeId: string | null | undefined, willUnload: boolean): 'allow' | 'block' | 'confirm' {
    if (exposure?.saving) return 'block';
    if (!exposure?.dirty || (!willUnload && routeId?.startsWith(accessPaths.permissions + '/'))) return 'allow';
    return 'confirm';
  }

  groupHref(id: string): ResolvedPathname {
    return permissionGroupHref(this.activeTab, this.location(), id);
  }
}
