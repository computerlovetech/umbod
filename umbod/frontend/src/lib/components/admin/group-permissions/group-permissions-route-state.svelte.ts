import type { ResolvedPathname } from '$app/types';
import { accessPaths, permissionGroupHref, type GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import { matchedPathname } from '#lib/workspace/navigation.js';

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

  groupHref(id: string): ResolvedPathname {
    return permissionGroupHref(this.activeTab, this.location(), id);
  }
}
