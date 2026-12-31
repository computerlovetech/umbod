import { SvelteMap, SvelteSet } from 'svelte/reactivity';
import type { PermissionCapabilityRef as Ref } from '#lib/admin/connector-grants.js';
import { capabilityChanges, capabilityPermissionId, type ConnectorCapability, type ConnectorPermissionTarget } from '#lib/admin/group-permissions.js';

interface GroupControls {
  readonly stale: boolean;
  readonly selectedConnectorIds: ReadonlySet<string>;
  readonly hasGroupChanges: boolean;
  readonly unavailableGrantedConnectors: readonly { id: string; displayName: string; status: string }[];
  resetGroupChanges(): void;
  syncConnectorAccess(id: string): void;
  hasConnectorAccess(id: string): boolean;
  inactiveCapabilityGrants(connector: ConnectorPermissionTarget): Ref[];
  removeUnavailableConnectorGrants(id: string): void;
  setConnectorPermission(id: string, checked: boolean): void;
}

type Source = { label: string; capabilities: Ref[] };

function index(refs: readonly Ref[]): SvelteMap<string, Ref> {
  return new SvelteMap(refs.map((ref) => [capabilityPermissionId(ref), ref]));
}

function connectorRefs({ id, capabilities }: ConnectorPermissionTarget): Ref[] {
  return capabilities.map(({ kind, key }) => ({ connectorId: id, kind, key }));
}

export abstract class ConnectorEditor {
  abstract readonly group: GroupControls | null;
  abstract retrySelection: () => void | Promise<void>;
  protected abstract persist(): Promise<boolean>;

  editorStatus = $state<'idle' | 'loading' | 'ready' | 'failed'>('idle');
  editorError = $state<string | null>(null);
  saving = $state(false);
  conflict = $state(false);
  protected disposed = $state(false);
  protected saveFeedback = $state<string | null>(null);
  expandedConnectorId = $state<string | null>(null);
  connectors = $state.raw<ConnectorPermissionTarget[]>([]);
  private baseline = $state.raw(index([]));
  private sources = $state.raw<Source[]>([]);
  private direct = $state.raw(index([]));
  protected capabilities = $derived([...this.direct.values()]);
  private assignable = $derived(index(this.connectors.flatMap(connectorRefs)));
  protected unavailableFor(connector: ConnectorPermissionTarget): Ref[] {
    const current = index(connectorRefs(connector));
    return this.capabilities.filter((ref) => ref.connectorId === connector.id && !current.has(capabilityPermissionId(ref)));
  }
  orphans = $derived(this.capabilities.filter((ref) => !this.assignable.has(capabilityPermissionId(ref))));
  private inherited = $derived.by(() => {
    const labels = new SvelteMap<string, string[]>();
    for (const source of this.sources) {
      for (const ref of source.capabilities) {
        const key = capabilityPermissionId(ref);
        labels.set(key, [...(labels.get(key) ?? []), source.label]);
      }
    }
    return labels;
  });
  private counts = $derived.by(() => {
    const counts = new SvelteMap<string, number>();
    const effective = new SvelteSet<string>();
    const count = (id: string, ref: Ref): void => {
      if (effective.has(id)) return;
      effective.add(id);
      counts.set(ref.connectorId, (counts.get(ref.connectorId) ?? 0) + 1);
    };
    for (const [id, ref] of this.direct) {
      if (this.group || this.assignable.has(id)) count(id, ref);
    }
    for (const id of this.inherited.keys()) {
      const ref = this.assignable.get(id);
      if (ref) count(id, ref);
    }
    return counts;
  });
  protected editable = $derived(!this.disposed && !this.saving && !this.conflict && this.editorStatus === 'ready');
  protected directChanges = $derived(capabilityChanges(this.baseline, this.direct));
  hasUnsavedChanges = $derived.by(() => this.directChanges.length > 0 || !!this.group?.hasGroupChanges);
  canSave = $derived(this.editable && this.hasUnsavedChanges);
  saveMessage = $derived(this.conflict ? 'Permissions or memberships changed. Reload before editing again.' : this.saveFeedback);

  protected acceptCapabilities(refs: Ref[], sources: Source[] = []): void {
    this.baseline = index(refs);
    this.sources = sources;
    this.restoreCapabilities(refs);
  }

  protected restoreCapabilities(refs: Ref[]): void {
    this.direct = index(refs);
  }

  discardSelectedDraft = (): void => {
    if (this.disposed || this.saving) return;
    this.direct = new SvelteMap(this.baseline);
    this.group?.resetGroupChanges();
    this.clearSaveFeedback();
  };

  clearSaveFeedback(): void {
    this.saveFeedback = null;
  }

  save = async (): Promise<boolean> => {
    if (!this.canSave) return false;
    this.saving = true;
    this.clearSaveFeedback();
    try {
      return await this.persist();
    } catch {
      if (!this.disposed) this.saveFeedback = 'Permissions could not be saved. Try again.';
      return false;
    } finally {
      if (!this.disposed) this.saving = false;
    }
  };

  dispose = (): void => {
    this.disposed = true;
  };

  toggleConnectorExpansion = (id: string): void => {
    this.expandedConnectorId = this.expandedConnectorId === id ? null : id;
  };

  sourceLabels(ref: Ref): string[] {
    return this.inherited.get(capabilityPermissionId(ref)) ?? [];
  }

  grantedCapabilityCount = (id: string): number => this.counts.get(id) ?? 0;
  connectorIsGranted = (id: string): boolean => this.group?.hasConnectorAccess(id) ?? this.counts.has(id);
  capabilityIsGranted = (ref: Ref): boolean => this.direct.has(capabilityPermissionId(ref));

  setCapabilityPermission = (ref: Ref, checked: boolean): void => {
    this.setCapabilityPermissions(ref.connectorId, [ref], checked);
  };

  setCapabilityPermissions = (
    connectorId: string, items: readonly Pick<ConnectorCapability, 'kind' | 'key'>[], checked: boolean
  ): void => {
    if (!this.editable || !items.length) return;
    const refs = index(items.map(({ kind, key }) => ({ connectorId, kind, key })));
    if (checked && (refs.size !== items.length || [...refs.keys()].some((id) => !this.assignable.has(id)))) return;
    for (const [id, ref] of refs) {
      if (checked) this.direct.set(id, ref);
      else this.direct.delete(id);
    }
    this.group?.syncConnectorAccess(connectorId);
    this.clearSaveFeedback();
  };
}
