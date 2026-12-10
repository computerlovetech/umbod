import { capabilityKindSections, capabilityPermissionId, permissionSetDifference, type CapabilityKind, type ConnectorCapability, type ConnectorPermissionTarget, type GroupPermissionSnapshot, type GroupPermissionSummary } from '#lib/admin/group-permissions.js';
import { BrowserRequestError } from '#lib/admin/infrastructure/browser-request.js';
import { AuthenticationRequiredError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';
import { BrowserGroupPermissionsLoader, type GroupPermissionsLoader, type ConnectorPresentationSummary } from './group-permissions-loader';
import { BrowserGroupPermissionsSaver, type GroupPermissionsSaver } from './group-permissions-saver';

export type GroupPermissionCapabilityRef = {
  connectorId: string;
  kind: CapabilityKind;
  key: string;
};

export type GroupPermissionToolRef = {
  connectorId: string;
  operationName: string;
};

export type GroupPermissionSet = {
  groupId: string;
  connectorIds: string[];
  capabilities: GroupPermissionCapabilityRef[];
};

export type ConnectorTool = {
  operationName: string;
  label: string;
  description: string;
};

export type GroupPermissionsInitialData = {
  groups: GroupPermissionSummary[];
  preloadedGroup: GroupPermissionSnapshot | null;
  assignableTargets: ConnectorPermissionTarget[];
  exactMatchGuidance: string;
  initialTarget: { connectorId: string; operationId: string } | null;
  originHref: string | null;
};

type UnsavedChangesDecision = 'cancel' | 'discard';

type ResolveUnsavedChangesResult = {
  pageData: Record<string, unknown>;
  selectedGroupId: string | null;
};

const groupsFromState = (pageData: Record<string, unknown>): GroupPermissionSnapshot[] => {
  return Array.isArray(pageData.groups) ? (pageData.groups as GroupPermissionSnapshot[]) : [];
};

const stagedFromState = (pageData: Record<string, unknown>): Record<string, GroupPermissionSet> => {
  return isRecord(pageData.stagedPermissions) ? (pageData.stagedPermissions as Record<string, GroupPermissionSet>) : {};
};

const isRecord = (value: unknown): value is Record<string, unknown> => {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
};

const clonePermissionSet = (permissionSet: GroupPermissionSet): GroupPermissionSet => {
  return {
    groupId: permissionSet.groupId,
    connectorIds: [...permissionSet.connectorIds],
    capabilities: permissionSet.capabilities.map((capability) => ({ ...capability }))
  };
};

const emptyPermissionSet = (groupId: string): GroupPermissionSet => {
  return { groupId, connectorIds: [], capabilities: [] };
};

const permissionSetForStaging = (pageData: Record<string, unknown>, groupId: string): GroupPermissionSet => {
  return clonePermissionSet(
    stagedPermissionSetFromState(pageData, groupId) ?? persistedPermissionSetFromState(pageData, groupId) ?? emptyPermissionSet(groupId)
  );
};

const withStagedPermissionSet = (pageData: Record<string, unknown>, permissionSet: GroupPermissionSet): Record<string, unknown> => {
  return {
    ...pageData,
    currentGroupId: permissionSet.groupId,
    stagedPermissions: {
      ...stagedFromState(pageData),
      [permissionSet.groupId]: clonePermissionSet(permissionSet)
    }
  };
};

const permissionSetsAreEqual = (first: GroupPermissionSet | null, second: GroupPermissionSet | null): boolean => {
  if (first === null || second === null) {
    return first === second;
  }

  return JSON.stringify(normalizePermissionSet(first)) === JSON.stringify(normalizePermissionSet(second));
};

const normalizePermissionSet = (permissionSet: GroupPermissionSet): GroupPermissionSet => {
  return {
    groupId: permissionSet.groupId,
    connectorIds: [...permissionSet.connectorIds].sort(),
    capabilities: [...permissionSet.capabilities].sort((first, second) => {
      return capabilityPermissionId(first).localeCompare(capabilityPermissionId(second));
    })
  };
};

export const grantPermissionInState = (
  pageData: Record<string, unknown>,
  groupId: string,
  capability: { connectorId: string; kind?: CapabilityKind; key?: string }
): Record<string, unknown> => {
  const permissionSet = permissionSetForStaging(pageData, groupId);

  if (!permissionSet.connectorIds.includes(capability.connectorId)) {
    permissionSet.connectorIds = [...permissionSet.connectorIds, capability.connectorId];
  }

  if (
    capability.kind !== undefined &&
    capability.key !== undefined &&
    !permissionSet.capabilities.some(
      (existing) =>
        existing.connectorId === capability.connectorId &&
        existing.kind === capability.kind &&
        existing.key === capability.key
    )
  ) {
    permissionSet.capabilities = [
      ...permissionSet.capabilities,
      { connectorId: capability.connectorId, kind: capability.kind, key: capability.key }
    ];
  }

  return withStagedPermissionSet(pageData, permissionSet);
};

export const revokeConnectorFromState = (pageData: Record<string, unknown>, groupId: string, connectorId: string): Record<string, unknown> => {
  const permissionSet = permissionSetForStaging(pageData, groupId);
  permissionSet.connectorIds = permissionSet.connectorIds.filter((existing) => existing !== connectorId);
  permissionSet.capabilities = permissionSet.capabilities.filter((capability) => capability.connectorId !== connectorId);
  return withStagedPermissionSet(pageData, permissionSet);
};

export const revokeCapabilityFromState = (
  pageData: Record<string, unknown>,
  groupId: string,
  capability: GroupPermissionCapabilityRef
): Record<string, unknown> => {
  const permissionSet = permissionSetForStaging(pageData, groupId);
  permissionSet.capabilities = permissionSet.capabilities.filter(
    (existing) =>
      existing.connectorId !== capability.connectorId ||
      existing.kind !== capability.kind ||
      existing.key !== capability.key
  );
  if (!permissionSet.capabilities.some((existing) => existing.connectorId === capability.connectorId)) {
    permissionSet.connectorIds = permissionSet.connectorIds.filter((connectorId) => connectorId !== capability.connectorId);
  }
  return withStagedPermissionSet(pageData, permissionSet);
};

export const revokeToolFromState = (
  pageData: Record<string, unknown>,
  groupId: string,
  tool: GroupPermissionToolRef
): Record<string, unknown> => {
  return revokeCapabilityFromState(pageData, groupId, {
    connectorId: tool.connectorId,
    kind: 'tool',
    key: tool.operationName
  });
};

export const stagedPermissionSetFromState = (pageData: Record<string, unknown>, groupId: string): GroupPermissionSet | null => {
  const permissionSet = stagedFromState(pageData)[groupId];
  return permissionSet === undefined ? null : clonePermissionSet(permissionSet);
};

const persistedSnapshotFromState = (pageData: Record<string, unknown>, groupId: string): GroupPermissionSnapshot | undefined => {
  const snapshot = groupsFromState(pageData).find((group) => group.groupId === groupId);
  return Array.isArray(snapshot?.connectorIds) && Array.isArray(snapshot.capabilities) ? snapshot : undefined;
};

export const persistedPermissionSetFromState = (pageData: Record<string, unknown>, groupId: string): GroupPermissionSet | null => {
  const snapshot = persistedSnapshotFromState(pageData, groupId);
  return snapshot === undefined ? null : clonePermissionSet(snapshot);
};

export const hasUnsavedChangesInState = (pageData: Record<string, unknown>, groupId: string): boolean => {
  const stagedPermissionSet = stagedPermissionSetFromState(pageData, groupId);
  if (stagedPermissionSet === null) {
    return false;
  }

  return !permissionSetsAreEqual(stagedPermissionSet, persistedPermissionSetFromState(pageData, groupId));
};

export const stageGroupSelectionWithUnsavedChanges = (pageData: Record<string, unknown>, groupId: string): Record<string, unknown> => {
  return {
    ...pageData,
    pendingGroupId: groupId,
    unsavedChangesWarning: 'You have unsaved changes. Discard them or cancel before switching groups.'
  };
};

export const resolveUnsavedChangesInState = (pageData: Record<string, unknown>, decision: UnsavedChangesDecision): ResolveUnsavedChangesResult => {
  if (decision === 'cancel') {
    return {
      pageData: {
        ...pageData,
        pendingGroupId: null,
        unsavedChangesWarning: null
      },
      selectedGroupId: typeof pageData.currentGroupId === 'string' ? pageData.currentGroupId : null
    };
  }

  const pendingGroupId = typeof pageData.pendingGroupId === 'string' ? pageData.pendingGroupId : null;
  const currentGroupId = typeof pageData.currentGroupId === 'string' ? pageData.currentGroupId : null;
  const stagedPermissions = { ...stagedFromState(pageData) };
  if (currentGroupId !== null) delete stagedPermissions[currentGroupId];

  return {
    pageData: {
      ...pageData,
      stagedPermissions,
      pendingGroupId: null,
      unsavedChangesWarning: null
    },
    selectedGroupId: pendingGroupId
  };
};

export class GroupPermissionsState {
  pageData = $state.raw<Record<string, unknown>>({});
  private saveFeedback = $state<string | null>(null);
  expandedConnectorId = $state<string | null>(null);
  selectedOperationId = $state<string | null>(null);
  connectors = $state.raw<ConnectorPermissionTarget[]>([]);
  editorStatus = $state<'unselected' | 'loading' | 'ready' | 'failed'>('unselected');
  editorError = $state<string | null>(null);
  private readonly constructorTarget: { connectorId: string; operationId: string } | null;
  private appliedTarget: string | undefined;
  private savingInProgress = $state(false);
  readonly originHref: string | null;
  deepLinkedTargetAvailable = $state(true);
  private catalogue = $state.raw<GroupPermissionSummary[]>([]);
  private connectorSummaries = $state.raw<ConnectorPresentationSummary[] | null>(null);
  private metadataController: AbortController | null = null;
  private disposed = false;
  private serverData: GroupPermissionsInitialData;
  private readonly loader: GroupPermissionsLoader;
  private readonly groupCache = new Map<string, GroupPermissionSnapshot>();
  private targetsCache: ConnectorPermissionTarget[] | null = null;
  private requestGeneration = 0;
  private abortController: AbortController | null = null;

  constructor(
    data: GroupPermissionsInitialData,
    saveMessage: string | null,
    selectedGroupId: string | null,
    loader: GroupPermissionsLoader = new BrowserGroupPermissionsLoader(),
    private readonly saver: GroupPermissionsSaver = new BrowserGroupPermissionsSaver(),
    private readonly routeTarget?: () => { connectorId: string; operationId: string } | null
  ) {
    this.catalogue = data.groups;
    const requestedGroup = data.groups.some((group) => group.groupId === selectedGroupId) ? selectedGroupId : null;
    const selectedGroup = requestedGroup ?? data.preloadedGroup?.groupId ?? null;
    if (data.preloadedGroup !== null) this.groupCache.set(data.preloadedGroup.groupId, structuredClone(data.preloadedGroup));
    if (data.preloadedGroup !== null) this.targetsCache = data.assignableTargets;
    this.pageData = {
      ...data,
      groups: data.groups.map((group) => this.groupCache.get(group.groupId) ?? emptyPermissionSet(group.groupId)),
      currentGroupId: selectedGroup,
      stagedPermissions: {}
    };
    this.serverData = data;
    this.loader = loader;
    this.connectors = data.preloadedGroup === null ? [] : data.assignableTargets;
    this.constructorTarget = data.initialTarget;
    this.originHref = data.originHref;
    this.applyInitialTarget(this.connectors);
    this.editorStatus = selectedGroup === null ? 'unselected' : selectedGroup === data.preloadedGroup?.groupId ? 'ready' : 'loading';
    this.saveFeedback = saveMessage;
    if (this.editorStatus === 'ready') void this.loadConnectorSummaries();
    if (selectedGroup !== null && selectedGroup !== data.preloadedGroup?.groupId) void this.loadSelection(selectedGroup);
  }

  synchronizeCatalogue = (groups: GroupPermissionSummary[]): void => {
    if (this.disposed || groups === this.catalogue) return;
    const ids = new Set(groups.map((group) => group.groupId));
    for (const id of this.groupCache.keys()) if (!ids.has(id)) this.groupCache.delete(id);
    const selected = this.selectedGroupId;
    const retainedSelection = selected !== null && ids.has(selected) ? selected : null;
    const pending = typeof this.pageData.pendingGroupId === 'string' && ids.has(this.pageData.pendingGroupId) ? this.pageData.pendingGroupId : null;
    this.catalogue = groups;
    this.pageData = {
      ...this.pageData,
      groups: groups.map((group) => groupsFromState(this.pageData).find((permissionSet) => permissionSet.groupId === group.groupId) ?? emptyPermissionSet(group.groupId)),
      stagedPermissions: Object.fromEntries(Object.entries(stagedFromState(this.pageData)).filter(([id]) => ids.has(id))),
      currentGroupId: retainedSelection,
      pendingGroupId: pending,
      unsavedChangesWarning: pending === null ? null : this.pageData.unsavedChangesWarning
    };
    if (selected !== retainedSelection) {
      this.saveFeedback = null;
      ++this.requestGeneration;
      this.abortController?.abort();
      this.connectors = [];
      this.editorStatus = 'unselected';
      this.editorError = null;
      this.expandedConnectorId = null;
      this.selectedOperationId = null;
    }
  };

  dispose = (): void => {
    this.disposed = true;
    this.metadataController?.abort();
    this.metadataController = null;
    ++this.requestGeneration;
    this.abortController?.abort();
  };

  get groupSummaries(): readonly Readonly<GroupPermissionSummary>[] { return this.catalogue; }

  groupMetadata = (groupId: string): GroupPermissionSummary | undefined => this.catalogue.find((group) => group.groupId === groupId);

  selectedGroupId = $derived(typeof this.pageData.currentGroupId === 'string' && this.groupMetadata(this.pageData.currentGroupId) ? this.pageData.currentGroupId : null);
  groups = $derived(this.catalogue.map((group) => persistedPermissionSetFromState(this.pageData, group.groupId) ?? emptyPermissionSet(group.groupId)));
  unsavedChangesWarning = $derived(typeof this.pageData.unsavedChangesWarning === 'string' ? this.pageData.unsavedChangesWarning : null);
  selectedPermissionSet = $derived.by(() => {
    if (this.selectedGroupId === null) {
      return null;
    }

    return stagedPermissionSetFromState(this.pageData, this.selectedGroupId) ?? persistedPermissionSetFromState(this.pageData, this.selectedGroupId) ?? emptyPermissionSet(this.selectedGroupId);
  });
  unavailableGrantedConnectorIds = $derived.by((): string[] => {
    const assignableIds = new Set(this.connectors.map((connector) => connector.id));
    const grantedIds = new Set([
      ...(this.selectedPermissionSet?.connectorIds ?? []),
      ...(this.selectedPermissionSet?.capabilities ?? []).map((capability) => capability.connectorId)
    ]);
    return [...grantedIds].filter((connectorId) => !assignableIds.has(connectorId)).sort();
  });
  unavailableGrantedConnectors = $derived(this.unavailableGrantedConnectorIds.map((id) => {
    const summary = this.connectorSummaries?.find((connector) => connector.id === id);
    return {
      id,
      displayName: summary?.displayName ?? id,
      status: summary?.publicationStatus === 'unpublished' ? 'Unpublished' : 'Unavailable'
    };
  }));
  selectedPermissionChangesJson = $derived.by(() => {
    if (this.selectedGroupId === null || this.selectedPermissionSet === null) {
      return JSON.stringify({ connectors: [], capabilities: [] });
    }
    const persisted = persistedPermissionSetFromState(this.pageData, this.selectedGroupId) ?? emptyPermissionSet(this.selectedGroupId);
    return JSON.stringify(permissionSetDifference(persisted, this.selectedPermissionSet));
  });
  hasUnsavedChanges = $derived(this.selectedGroupId === null ? false : hasUnsavedChangesInState(this.pageData, this.selectedGroupId));
  selectedConnectorIds = $derived(new Set(this.selectedPermissionSet?.connectorIds ?? []));
  selectedCapabilityIds = $derived(new Set((this.selectedPermissionSet?.capabilities ?? []).map(capabilityPermissionId)));
  grantedCapabilityCounts = $derived.by(() => {
    const counts = new Map<string, number>();

    for (const capability of this.selectedPermissionSet?.capabilities ?? []) {
      counts.set(capability.connectorId, (counts.get(capability.connectorId) ?? 0) + 1);
    }

    return counts;
  });

  synchronizeServerData = (data: GroupPermissionsInitialData, saveMessage: string | null, selectedGroupId: string | null): void => {
    this.synchronizeCatalogue(data.groups);
    const currentGroupIds = new Set(data.groups.map((group) => group.groupId));
    for (const cachedGroupId of this.groupCache.keys()) {
      if (!currentGroupIds.has(cachedGroupId)) this.groupCache.delete(cachedGroupId);
    }

    if (data === this.serverData) {
      if (selectedGroupId !== null && data.groups.some((group) => group.groupId === selectedGroupId)) {
        this.pageData = { ...this.pageData, currentGroupId: selectedGroupId };
        void this.loadSelection(selectedGroupId);
      }
      this.saveFeedback = saveMessage;
      return;
    }

    const selectedGroup = data.groups.some((group) => group.groupId === selectedGroupId)
      ? selectedGroupId
      : data.groups.some((group) => group.groupId === this.selectedGroupId)
        ? this.selectedGroupId
        : data.preloadedGroup?.groupId ?? null;

    if (data.preloadedGroup !== null) {
      this.groupCache.set(data.preloadedGroup.groupId, structuredClone(data.preloadedGroup));
      this.targetsCache = data.assignableTargets;
      this.connectors = data.assignableTargets;
    }
    this.serverData = data;
    this.pageData = {
      ...data,
      groups: data.groups.map((group) => this.groupCache.get(group.groupId) ?? emptyPermissionSet(group.groupId)),
      currentGroupId: selectedGroup,
      stagedPermissions: {}
    };
    this.saveFeedback = saveMessage;
    if (selectedGroup !== null) void this.loadSelection(selectedGroup);
  };

  get initialTarget(): { connectorId: string; operationId: string } | null {
    return this.routeTarget === undefined ? this.constructorTarget : this.routeTarget();
  }

  get saving(): boolean { return this.savingInProgress; }

  private selectedSnapshot = $derived(this.selectedGroupId === null ? undefined : persistedSnapshotFromState(this.pageData, this.selectedGroupId));

  get saveMessage(): string | null {
    if (this.hasUnsavedChanges && this.selectedSnapshot?.groupInstance === undefined) {
      return 'Group identity is unavailable. Reload the page before editing permissions.';
    }
    return this.saveFeedback;
  }

  get canSave(): boolean {
    return !this.disposed && !this.saving && this.editorStatus === 'ready' && this.hasUnsavedChanges &&
      this.selectedSnapshot?.groupInstance !== undefined;
  }

  ensureSelection = (groupId: string): void => {
    if (this.disposed) return;
    if (this.selectedGroupId === groupId && (this.editorStatus === 'ready' || this.editorStatus === 'loading')) {
      if (this.editorStatus === 'ready') this.applyInitialTarget(this.connectors);
      return;
    }
    this.selectGroup(groupId);
  };

  selectGroup = (groupId: string): void => {
    if (this.disposed || this.saving || !this.groupMetadata(groupId)) return;
    if (this.selectedGroupId === groupId && (this.editorStatus === 'ready' || this.editorStatus === 'loading')) {
      this.refreshRouteTarget();
      return;
    }
    if (this.selectedGroupId !== null && this.selectedGroupId !== groupId && this.hasUnsavedChanges) {
      this.pageData = stageGroupSelectionWithUnsavedChanges(this.pageData, groupId);
      return;
    }

    this.expandedConnectorId = null;
    this.selectedOperationId = null;
    this.appliedTarget = undefined;
    this.saveFeedback = null;
    this.pageData = { ...this.pageData, currentGroupId: groupId };
    void this.loadSelection(groupId);
  };

  retrySelection = (): void => {
    if (!this.saving && this.selectedGroupId !== null) void this.loadSelection(this.selectedGroupId);
  };

  private loadConnectorSummaries = async (): Promise<void> => {
    if (this.disposed || this.connectorSummaries !== null || this.metadataController !== null || this.unavailableGrantedConnectorIds.length === 0) return;
    const controller = new AbortController();
    this.metadataController = controller;
    try {
      const summaries = await this.loader.loadConnectorSummaries(controller.signal);
      if (!this.disposed && this.metadataController === controller && !controller.signal.aborted) {
        this.connectorSummaries = summaries.map((summary) => ({ ...summary }));
      }
    } catch {
      return;
    } finally {
      if (this.metadataController === controller) this.metadataController = null;
    }
  };

  private loadSelection = async (groupId: string): Promise<boolean> => {
    if (this.disposed || !this.groupMetadata(groupId)) return false;
    const generation = ++this.requestGeneration;
    this.abortController?.abort();
    this.abortController = new AbortController();
    this.editorStatus = 'loading';
    this.editorError = null;

    try {
      const cachedGroup = this.groupCache.get(groupId);
      const detailPromise = cachedGroup !== undefined
        ? Promise.resolve(cachedGroup)
        : this.loader.loadGroup(groupId, this.abortController.signal).then((detail) => {
            if (!this.disposed && generation === this.requestGeneration && this.groupMetadata(groupId)) this.groupCache.set(groupId, detail);
            return detail;
          });
      const targetsPromise = this.targetsCache !== null
        ? Promise.resolve(this.targetsCache)
        : this.loader.loadAssignableTargets(this.abortController.signal).then((targets) => {
            if (generation === this.requestGeneration && this.selectedGroupId === groupId) {
              this.targetsCache = targets;
            }
            return targets;
          });
      const [detail, targets] = await Promise.all([detailPromise, targetsPromise]);
      if (!this.isCurrentSelection(groupId, generation)) return false;
      this.connectors = targets;
      const groups = groupsFromState(this.pageData);
      this.pageData = {
        ...this.pageData,
        groups: groups.map((group) => group.groupId === groupId ? structuredClone(detail) : group)
      };
      this.editorStatus = 'ready';
      void this.loadConnectorSummaries();
      this.applyInitialTarget(targets);
      return true;
    } catch (error) {
      if (!this.isCurrentSelection(groupId, generation)) return false;
      if (error instanceof DOMException && error.name === 'AbortError') return false;
      if (!(error instanceof AuthenticationRequiredError || error instanceof BrowserRequestError || error instanceof SchemaValidationError)) throw error;
      this.editorStatus = 'failed';
      this.editorError = error instanceof AuthenticationRequiredError
        ? 'Sign in again to load permissions.'
        : 'Permission data could not be loaded. Try again.';
      return false;
    }
  };

  private isCurrentSelection(groupId: string, generation: number): boolean {
    return !this.disposed && generation === this.requestGeneration && this.selectedGroupId === groupId;
  }

  refreshRouteTarget = (): void => {
    if (!this.disposed && this.appliedTarget !== JSON.stringify(this.initialTarget)) this.applyInitialTarget(this.connectors);
  };

  private applyInitialTarget = (targets: ConnectorPermissionTarget[]): void => {
    const target = this.initialTarget;
    const targetKey = JSON.stringify(target);
    if (target === null) {
      if (this.appliedTarget === targetKey) return;
      this.appliedTarget = targetKey;
      this.deepLinkedTargetAvailable = true;
      this.expandedConnectorId = null;
      this.selectedOperationId = null;
      return;
    }
    const available = targets.some(
      (connector) =>
        connector.id === target.connectorId &&
        connector.capabilities.some(
          (capability) => capability.kind === 'tool' && capability.key === target.operationId
        )
    );
    if (this.appliedTarget === targetKey && this.deepLinkedTargetAvailable === available) return;
    this.appliedTarget = targetKey;
    this.deepLinkedTargetAvailable = available;
    this.expandedConnectorId = available ? target.connectorId : null;
    this.selectedOperationId = available ? target.operationId : null;
  };

  discardSelectedDraft = (): void => {
    if (this.disposed || this.saving || this.selectedGroupId === null) return;
    const stagedPermissions = { ...stagedFromState(this.pageData) };
    delete stagedPermissions[this.selectedGroupId];
    this.pageData = { ...this.pageData, stagedPermissions, pendingGroupId: null, unsavedChangesWarning: null };
  };

  save = async (): Promise<boolean> => {
    const persisted = this.selectedSnapshot;
    const draft = this.selectedPermissionSet;
    if (!this.canSave || persisted?.groupInstance === undefined || draft === null) return false;
    const { groupId, groupInstance } = persisted;
    const generation = this.requestGeneration;
    this.savingInProgress = true;
    this.saveFeedback = null;
    try {
      const result = await this.saver.save(groupId, groupInstance, permissionSetDifference(persisted, draft));
      if (!this.isCurrentSelection(groupId, generation)) return false;
      return await this.refreshAfterWrite(groupId, groupInstance, result === 'group_instance_changed');
    } catch {
      if (this.isCurrentSelection(groupId, generation)) this.saveFeedback = 'Permissions could not be saved. Try again.';
      return false;
    } finally {
      if (!this.disposed) this.savingInProgress = false;
    }
  };

  private async refreshAfterWrite(groupId: string, previousInstance: string, instanceChanged: boolean): Promise<boolean> {
    this.groupCache.delete(groupId);
    const stagedPermissions = { ...stagedFromState(this.pageData) };
    delete stagedPermissions[groupId];
    this.pageData = {
      ...this.pageData,
      groups: groupsFromState(this.pageData).map((group) => group.groupId === groupId ? emptyPermissionSet(groupId) : group),
      stagedPermissions,
      pendingGroupId: null,
      unsavedChangesWarning: null
    };
    const refreshing = this.loadSelection(groupId);
    const generation = this.requestGeneration;
    const refreshed = await refreshing;
    if (!this.isCurrentSelection(groupId, generation)) return false;
    if (!refreshed) {
      if (!instanceChanged && this.editorError !== null) this.editorError = `Permissions were saved. ${this.editorError}`;
      return false;
    }
    const currentInstance = this.selectedSnapshot?.groupInstance;
    if (instanceChanged || (currentInstance !== undefined && currentInstance !== previousInstance)) {
      this.saveFeedback = 'The group changed. Review its current permissions before editing again.';
      return false;
    }
    if (currentInstance === undefined) {
      this.saveFeedback = 'Group identity is unavailable. Reload the page before editing permissions.';
      return false;
    }
    return true;
  }

  resolveUnsavedChanges = (decision: UnsavedChangesDecision): void => {
    if (this.disposed || this.saving) return;
    const result = resolveUnsavedChangesInState(this.pageData, decision);
    this.pageData = { ...result.pageData, currentGroupId: result.selectedGroupId };
    if (decision === 'discard' && result.selectedGroupId !== null) void this.loadSelection(result.selectedGroupId);
  };

  markGroupSaved = (groupId: string): void => {
    if (this.disposed || !this.groupMetadata(groupId)) return;
    const stagedPermissions = { ...stagedFromState(this.pageData) };
    delete stagedPermissions[groupId];
    this.pageData = {
      ...this.pageData,
      currentGroupId: groupId,
      stagedPermissions
    };
    this.groupCache.delete(groupId);
    void this.loadSelection(groupId);
  };

  markGroupSaveRejected = (groupId: string, message: string): void => {
    this.saveFeedback = message;
    this.targetsCache = null;
    if (this.selectedGroupId === groupId) void this.loadSelection(groupId);
  };

  removeUnavailableConnectorGrants = (connectorId: string): void => {
    if (this.editorStatus !== 'ready' || this.selectedGroupId === null || !this.unavailableGrantedConnectorIds.includes(connectorId)) {
      return;
    }
    this.setConnectorPermission(connectorId, false);
  };

  setConnectorPermission = (connectorId: string, checked: boolean): void => {
    if (this.disposed || this.saving || this.editorStatus !== 'ready' || this.selectedGroupId === null) {
      return;
    }

    if (checked && !this.connectors.some((connector) => connector.id === connectorId)) return;

    if (!checked && this.expandedConnectorId === connectorId) {
      this.expandedConnectorId = null;
    }

    this.pageData = checked
      ? grantPermissionInState(this.pageData, this.selectedGroupId, { connectorId })
      : revokeConnectorFromState(this.pageData, this.selectedGroupId, connectorId);
  };

  toggleConnectorExpansion = (connectorId: string): void => {
    this.expandedConnectorId = this.expandedConnectorId === connectorId ? null : connectorId;
    this.selectedOperationId = null;
  };

  grantedCapabilityCount = (connectorId: string): number => {
    return this.grantedCapabilityCounts.get(connectorId) ?? 0;
  };

  grantedToolCount = (connectorId: string): number => {
    return this.grantedCapabilityCount(connectorId);
  };

  setCapabilityPermission = (capability: GroupPermissionCapabilityRef, checked: boolean): void => {
    if (this.disposed || this.saving || this.editorStatus !== 'ready' || this.selectedGroupId === null) {
      return;
    }

    if (checked && !this.connectors.some((connector) => connector.id === capability.connectorId && connector.capabilities.some((target) => target.kind === capability.kind && target.key === capability.key))) return;

    this.pageData = checked
      ? grantPermissionInState(this.pageData, this.selectedGroupId, capability)
      : revokeCapabilityFromState(this.pageData, this.selectedGroupId, capability);
  };

  setToolPermission = (tool: GroupPermissionToolRef, checked: boolean): void => {
    this.setCapabilityPermission({ connectorId: tool.connectorId, kind: 'tool', key: tool.operationName }, checked);
  };

  connectorIsGranted = (connectorId: string): boolean => {
    return this.selectedConnectorIds.has(connectorId);
  };

  capabilityIsGranted = (capability: GroupPermissionCapabilityRef): boolean => {
    return this.selectedCapabilityIds.has(capabilityPermissionId(capability));
  };

  toolIsGranted = (tool: GroupPermissionToolRef): boolean => {
    return this.capabilityIsGranted({ connectorId: tool.connectorId, kind: 'tool', key: tool.operationName });
  };

  capabilitiesBySection = (connector: ConnectorPermissionTarget): Array<{ kind: CapabilityKind; label: string; capabilities: ConnectorCapability[] }> => {
    return capabilityKindSections
      .map((section) => ({
        kind: section.kind,
        label: section.label,
        capabilities: connector.capabilities.filter((capability) => capability.kind === section.kind)
      }))
      .filter((section) => section.capabilities.length > 0);
  };
}
