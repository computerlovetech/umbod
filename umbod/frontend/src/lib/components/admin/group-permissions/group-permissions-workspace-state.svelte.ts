import { exactMatchGuidance, mapGroupPermissionSummary } from '#lib/admin/group-permissions.js';
import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import type { NamespaceAdministration } from '#lib/admin/filesystem/namespaces-port.js';
import { NamespaceManagementState } from '../filesystem/namespace-management-state.svelte';
import { GroupPermissionsState } from './group-permissions-state.svelte';
import type { GroupPermissionsLoader } from './group-permissions-loader';
import type { GroupPermissionsSaver } from './group-permissions-saver';
import type { GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import type { HeaderAccountIdentityState } from '#lib/header/accountIdentity.js';
import type { InternalProviders } from '#lib/admin/tool-exposure.js';
import { GroupExposureState } from './group-exposure-state.svelte';
import type { SkillGrantsState } from './skill-grants-state.svelte.js';

type WorkspaceGroup = Readonly<CatalogueGroup & { id: string }>;

export class GroupPermissionsWorkspaceState {
  readonly namespaces: NamespaceManagementState;
  private connectorState = $state.raw<GroupPermissionsState | null>(null);
  exposure = $state.raw<GroupExposureState>();
  private selection = $state<string | null>(null);
  private pending = $state<string | null>(null);
  private activeTab: GroupPermissionsTab = 'connectors';
  private disposed = false;
  private accountId: string | null | undefined;
  private summaries = $derived.by(() => this.catalogue().map(mapGroupPermissionSummary));
  private entries = $derived.by(() => this.catalogue().map((group) => ({ ...group, id: group.group_id })));

  constructor(
    private readonly catalogue: () => CatalogueGroup[],
    private readonly loader: GroupPermissionsLoader,
    private readonly saver: GroupPermissionsSaver,
    namespaceAdministration: NamespaceAdministration,
    private readonly internalProviders: InternalProviders,
    readonly skills: SkillGrantsState,
    initialGroupId: string | null = null,
    private readonly onSelection?: (id: string) => void
  ) {
    this.selection = this.resolveGroupId(initialGroupId);
    this.namespaces = new NamespaceManagementState(namespaceAdministration, () => this.selectedGroupId);
  }

  get connectors(): GroupPermissionsState | null { return this.connectorState; }
  get groupEntries(): readonly WorkspaceGroup[] { return this.entries; }
  get selectedGroupId(): string | null {
    return this.groupEntries.some((group) => group.id === this.selection) ? this.selection : null;
  }
  get selectedGroup(): WorkspaceGroup | null {
    return this.groupEntries.find((group) => group.id === this.selectedGroupId) ?? null;
  }
  get pendingSelection(): string | null { return this.pending; }
  get busy(): boolean { return this.exposure?.saving === true || this.connectorState?.saving === true || this.skills.pending || this.namespaces.writing || this.namespaces.editorOpen || this.namespaces.confirmingDelete; }
  get dirty(): boolean { return this.exposure?.dirty === true || this.connectorState?.hasUnsavedChanges === true || this.skills.hasUnsavedChanges || this.namespaces.hasUnsavedChanges; }

  activate = (tab: GroupPermissionsTab, requestedGroupId?: string | null): void => {
    if (this.disposed) return;
    this.activeTab = tab;
    if (requestedGroupId !== undefined) this.restoreRouteSelection(requestedGroupId);
    if (tab !== 'skills') this.skills.suspend();
    switch (tab) {
      case 'skills': this.skills.show(this.selectedGroupId); break;
      case 'filesystem': void this.namespaces.ensureLoaded(); break;
      case 'connectors': this.loadConnectors(); break;
      case 'tool-exposure': this.loadExposure(); break;
    }
  };

  observeAccountIdentity = (identity: HeaderAccountIdentityState): void => {
    if (this.disposed) return;
    this.namespaces.observeAccountIdentity(identity);
    const accountId = identity.kind === 'visible' ? identity.hiddenValues.id : null;
    if (accountId === this.accountId) return;
    const replacing = this.accountId !== undefined;
    this.accountId = accountId;
    if (replacing) {
      this.clearExposure();
      if (this.activeTab === 'tool-exposure') this.loadExposure();
      this.skills.hide();
      if (this.activeTab === 'skills') this.skills.show(this.selectedGroupId);
    }
  };

  private createConnectorEditor(): GroupPermissionsState {
    return new GroupPermissionsState({
      groups: this.summaries, preloadedGroup: null, assignableTargets: [], exactMatchGuidance
    }, null, this.selectedGroupId, this.loader, this.saver);
  }

  private clearExposure(): void {
    this.exposure?.dispose();
    this.exposure = undefined;
  }

  private loadExposure(): void {
    const group = this.selectedGroupId;
    if (this.exposure?.groupId === group) return;
    this.clearExposure();
    if (group !== null) this.exposure = new GroupExposureState(group, this.internalProviders, this.createConnectorEditor());
  }

  private loadConnectors(): void {
    this.connectorState ??= this.createConnectorEditor();
    this.connectorState.synchronizeCatalogue(this.summaries);
    const selectedGroupId = this.selectedGroupId;
    if (selectedGroupId !== null) this.connectorState.ensureSelection(selectedGroupId);
  }

  requestSelection = (id: string): void => {
    if (this.disposed || id === this.selectedGroupId || !this.hasGroup(id)) return;
    if (this.trySelection(id)) this.completeUserSelection(id);
  };

  private resolveGroupId(requestedGroupId: string | null): string | null {
    const groups = this.catalogue();
    return groups.find((group) => group.group_id === requestedGroupId)?.group_id ?? groups[0]?.group_id ?? null;
  }

  private restoreRouteSelection(requestedGroupId: string | null): void {
    const selectedGroupId = this.selectedGroupId;
    const nextGroupId = this.resolveGroupId(requestedGroupId);
    if (nextGroupId !== null && nextGroupId !== selectedGroupId && !this.trySelection(nextGroupId) && selectedGroupId !== null) {
      this.onSelection?.(selectedGroupId);
    }
  }

  private hasGroup(id: string): boolean {
    return this.groupEntries.some((group) => group.id === id);
  }

  private trySelection(id: string): boolean {
    if (this.busy) return false;
    if (this.dirty) {
      this.pending = id;
      return false;
    }
    this.commitSelection(id);
    return true;
  }

  resolveSelection = (decision: 'discard' | 'cancel'): void => {
    if (this.busy || this.disposed) return;
    const id = this.pending;
    this.pending = null;
    if (decision === 'discard' && id !== null && this.hasGroup(id)) {
      this.connectorState?.discardSelectedDraft();
      this.namespaces.discardSelectedDraft();
      this.skills.discardDraft();
      this.commitSelection(id);
      this.completeUserSelection(id);
    }
  };

  private commitSelection(id: string): void {
    this.pending = null;
    this.clearExposure();
    this.selection = id;
  }

  private completeUserSelection(id: string): void {
    this.onSelection?.(id);
    if (this.activeTab === 'tool-exposure') this.loadExposure();
    if (this.activeTab === 'connectors') this.loadConnectors();
    if (this.activeTab === 'skills') this.skills.show(id);
  }

  dispose = (): void => {
    this.disposed = true;
    this.clearExposure();
    this.connectorState?.dispose();
    this.namespaces.dispose();
    this.skills.hide();
  };
}
