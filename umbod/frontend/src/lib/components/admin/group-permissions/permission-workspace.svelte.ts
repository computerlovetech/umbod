import type { GroupPermissionTarget } from '#lib/admin/permission-targets.js';
import type { GroupExposureState } from './group-exposure-state.svelte';
import type { ManagedExposure } from './managed-exposure.svelte';
import type { ConnectorEditor } from './connector-editor.svelte';
import type { SkillGrantsState } from './skill-grants-state.svelte';
import { untrack } from 'svelte';
import type { HeaderAccountIdentityState } from '#lib/header/accountIdentity.js';
import type { GroupPermissionsRouteState } from './group-permissions-route-state.svelte';
import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import type { GroupPermissionsWorkspaceState } from './group-permissions-workspace-state.svelte';
import { ManagedSelection, type ManagedDependencies } from './managed-selection.svelte';
import type { ManagedPicker, TargetEntry } from './target-pickers.js';

export class PermissionWorkspace {
  constructor(
    readonly route: GroupPermissionsRouteState,
    private readonly account: () => HeaderAccountIdentityState,
    private readonly catalogue: () => CatalogueGroup[],
    private readonly createGroup: (recipient: GroupPermissionTarget) => GroupPermissionsWorkspaceState,
    private readonly dependencies: (picker: ManagedPicker) => ManagedDependencies,
    private readonly navigate: (id: string) => void
  ) {}

  private groupEntries = $derived.by(() => {
    const { picker } = this.route.selection;
    if (!picker || 'directory' in picker) return [];
    return this.catalogue().filter((group) => picker.valid(group.group_id)).map((group) => ({ ...group, id: group.group_id }));
  });

  private selectedGroup = $derived.by(() => {
    const { picker, id, valid } = this.route.selection;
    if (!valid || !picker || 'directory' in picker) return null;
    const groups = this.groupEntries;
    return (id === null ? groups[0] : groups.find((group) => group.id === id)) ?? null;
  });

  private reselection = $state(0);

  private scope = $derived.by(() => {
    const { picker, id, valid } = this.route.selection;
    const account = this.account();
    return JSON.stringify([picker?.kind, id, valid, this.reselection, this.route.requestedTab,
      account.kind === 'visible' ? account.hiddenValues.id : null]);
  });

  private generation = $derived.by(() => this.route.pickers());

  private binding = $derived.by(() => ({
    scope: this.scope, generation: this.generation, instance: untrack(() => this.selectedGroup?.instance_id)
  }));
  private registrationMatches = $derived(this.binding.instance === this.selectedGroup?.instance_id);

  private owner = $derived.by(() => {
    const binding = this.binding;
    const registered = this.registrationMatches;
    return untrack(() => {
      const { picker, id, valid } = this.route.selection;
      const tab = this.route.activeTab;
      const group = this.selectedGroup;
      const eligible = valid && !!picker && tab === this.route.requestedTab;
      const state = !eligible ? null
        : 'directory' in picker ? new ManagedSelection(picker, id, tab, this.dependencies(picker))
        : registered && group ? this.createGroup({ group_id: group.id, target: { kind: picker.kind, target_id: group.instance_id } }) : null;
      return { binding, empty: eligible && registered && id === null && !state, state, tab, id };
    });
  });

  get group(): GroupPermissionsWorkspaceState | null {
    const { state } = this.owner;
    return state instanceof ManagedSelection ? null : state;
  }

  get managed(): ManagedSelection | null {
    const { state } = this.owner;
    return state instanceof ManagedSelection ? state : null;
  }

  get invalid(): boolean {
    return !this.owner.state && !this.owner.empty;
  }

  get target(): TargetEntry | null {
    return this.invalid ? null : this.managed?.target ?? this.selectedGroup;
  }

  get targetId(): string | null { return this.target?.id ?? this.owner.id; }
  get entries(): readonly TargetEntry[] { return this.managed?.entries ?? this.groupEntries; }
  get busy(): boolean { return !!this.owner.state?.busy; }
  get dirty(): boolean { return !!this.owner.state?.dirty; }
  get connectors(): ConnectorEditor | null { return this.owner.state?.connectors ?? null; }
  get skills(): SkillGrantsState | null { return this.owner.state?.skills ?? null; }

  get exposure(): GroupExposureState | ManagedExposure | null {
    return this.owner.state?.exposure ?? null;
  }

  select = (id: string): void => {
    if (this.busy || this.target?.id === id || !this.entries.some((entry) => entry.id === id)) return;
    if (this.invalid && this.selectedGroup?.id === id) this.reselection++;
    else this.navigate(id);
  };

  activate = (): (() => void) | undefined => {
    const { state, tab } = this.owner;
    if (!state) return;
    untrack(() => {
      if (state instanceof ManagedSelection) void state.retry();
      else state.activate(tab);
    });
    return state.dispose;
  };
}
