import { z } from 'zod';
import type { GroupPermissionsInitialTarget } from '#lib/admin/group-permissions.js';
import { accessPaths, type GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import { matchedPathname } from '#lib/workspace/navigation.js';

const targetValue = z.string().min(1).max(200).regex(/^[^\u0000-\u001F\u007F]+$/);
const targetSchema = z.object({ connectorId: targetValue, operationId: targetValue });

export class GroupPermissionsRouteState {
  constructor(private readonly location: () => URL, private readonly filesystemEnabled: () => boolean = (): boolean => true) {}

  get activeTab(): GroupPermissionsTab {
    return this.filesystemEnabled() && matchedPathname(this.location().pathname) === accessPaths.filesystem ? 'filesystem' : 'connectors';
  }

  get requestedGroupId(): string | null {
    return this.location().searchParams.get('group');
  }

  get description(): string {
    return this.filesystemEnabled()
      ? 'Choose a group to manage connector permissions and shared namespace access.'
      : 'Choose a group to manage connector permissions.';
  }

  get initialTarget(): GroupPermissionsInitialTarget | null {
    if (this.activeTab !== 'connectors') return null;
    const query = this.location().searchParams;
    const result = targetSchema.safeParse({ connectorId: query.get('connector'), operationId: query.get('operation') });
    return result.success ? result.data : null;
  }

  get backHref(): string | null {
    const target = this.initialTarget;
    return target ? `/admin/openapi-connectors/${encodeURIComponent(target.connectorId)}` : null;
  }
}
