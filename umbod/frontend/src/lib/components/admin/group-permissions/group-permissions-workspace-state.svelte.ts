import type { GroupPermissionTarget, GroupTargetGrants } from '#lib/admin/permission-targets.js';
import type { SkillSources } from '#lib/admin/skill-sources/port.js';
import { GroupNamespaces } from './group-namespaces.svelte';
import { groupSkillAdapter } from './skill-grant-adapters';
import { GroupPermissionsState } from './group-permissions-state.svelte';
import type { GroupPermissionsLoader } from './group-permissions-loader';
import type { GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import { GroupExposureState } from './group-exposure-state.svelte';
import { SkillGrantsState } from './skill-grants-state.svelte.js';

export class GroupPermissionsWorkspaceState {
  connectors = $state.raw<GroupPermissionsState | null>(null);
  exposure = $state.raw<GroupExposureState | null>(null);
  skills = $state.raw<SkillGrantsState | null>(null);
  namespaces = $state.raw<GroupNamespaces | null>(null);
  private lifecycle: 'idle' | 'active' | 'disposed' = 'idle';

  constructor(
    private readonly recipient: GroupPermissionTarget,
    private readonly loader: GroupPermissionsLoader,
    private readonly api: GroupTargetGrants,
    private readonly sources: Pick<SkillSources, 'list'>
  ) {}

  get busy(): boolean {
    return !!(this.exposure?.saving || this.connectors?.saving || this.skills?.pending ||
      this.namespaces?.savingPermissions);
  }

  get dirty(): boolean {
    return !!(this.exposure?.dirty || this.connectors?.hasUnsavedChanges ||
      this.skills?.hasUnsavedChanges || this.namespaces?.hasUnsavedChanges);
  }

  activate(tab: GroupPermissionsTab): void {
    if (this.lifecycle !== 'idle') return;
    this.lifecycle = 'active';
    const { recipient, api } = this;
    switch (tab) {
      case 'skills':
        this.skills = new SkillGrantsState(groupSkillAdapter(api, recipient), this.sources);
        this.skills.show(recipient.group_id);
        break;
      case 'filesystem':
        this.namespaces = new GroupNamespaces(recipient, api);
        void this.namespaces.load();
        break;
      case 'connectors':
        this.connectors = new GroupPermissionsState(recipient, this.loader, api);
        break;
      case 'tool-exposure':
        this.exposure = new GroupExposureState(recipient, api, this.loader);
    }
  }

  dispose = (): void => {
    this.lifecycle = 'disposed';
    this.exposure?.dispose();
    this.connectors?.dispose();
    this.namespaces?.dispose();
    this.skills?.hide();
  };
}
