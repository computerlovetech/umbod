import { SvelteSet } from 'svelte/reactivity';
import { connectorChanges, isSdkGrant, type ConnectorPermissionTarget, type GroupPermissionCapabilityRef, type GroupPermissionSnapshot } from '#lib/admin/group-permissions.js';
import { accessDenied, changedGroup, groupConflict } from './group-errors';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupPermissionsLoader, ConnectorInventory } from './group-permissions-loader';
import type { GroupPermissionTarget, GroupTargetGrants } from '#lib/admin/permission-targets.js';

import { ConnectorEditor } from './connector-editor.svelte';

export class GroupPermissionsState extends ConnectorEditor {
  readonly group = this;
  stale = $state(false);
  selectedConnectorIds = new SvelteSet<string>();
  private snapshot = $state.raw<GroupPermissionSnapshot>();
  private inventory = $state.raw<ConnectorInventory>();
  private connectorChanges = $derived(this.editorStatus === 'ready' && this.snapshot
    ? connectorChanges(this.snapshot.connectorIds, this.selectedConnectorIds) : []);
  hasGroupChanges = $derived(this.connectorChanges.length > 0);
  private abortController: AbortController | null = null;

  constructor(
    private readonly recipient: GroupPermissionTarget,
    private readonly loader: GroupPermissionsLoader,
    private readonly api: Pick<GroupTargetGrants, 'patchGroupConnectors'>
  ) {
    super();
    void this.loadSelection();
  }

  private acceptSnapshot(): void {
    this.acceptCapabilities(this.snapshot?.capabilities ?? []);
    this.resetGroupChanges();
  }

  resetGroupChanges(): void {
    if (this.editorStatus !== 'ready') return;
    this.selectedConnectorIds.clear();
    for (const id of this.snapshot?.connectorIds ?? []) this.selectedConnectorIds.add(id);
  }

  override dispose = (): void => {
    this.disposed = true;
    this.abortController?.abort();
  };

  unavailableGrantedConnectorIds = $derived.by((): string[] => {
    const assignableIds = new SvelteSet(this.connectors.map((connector) => connector.id));
    const grantedIds = new SvelteSet([
      ...this.selectedConnectorIds,
      ...this.capabilities.map((capability) => capability.connectorId)
    ]);
    return [...grantedIds].filter((connectorId) => !assignableIds.has(connectorId)).sort();
  });
  unavailableGrantedConnectors = $derived(this.unavailableGrantedConnectorIds.map((id) => {
    const summary = this.inventory?.summaries.find((connector) => connector.id === id);
    return {
      id,
      displayName: summary?.displayName ?? id,
      status: summary?.publicationStatus === 'unpublished' ? 'Unpublished' : 'Unavailable'
    };
  }));
  selectedChanges = $derived({ connectors: this.connectorChanges, capabilities: this.directChanges });

  retrySelection = (): void => {
    if (!this.stale && !this.saving && this.editorStatus === 'failed') void this.loadSelection();
  };

  private loadSelection = async (): Promise<boolean> => {
    if (this.disposed) return false;
    const { recipient } = this;
    this.abortController?.abort();
    this.abortController = new AbortController();
    const { signal } = this.abortController;
    this.editorStatus = 'loading';
    this.editorError = null;

    try {
      const detail = this.snapshot ?? this.loader.loadGroup(recipient, signal).then((snapshot) => {
        if (!signal.aborted && snapshot.groupId === recipient.group_id && snapshot.groupInstance === recipient.target.target_id) {
          this.snapshot = snapshot;
        }
      });
      const inventory = this.inventory ?? this.loader.loadConnectorInventory(signal).then((result) => {
        if (!signal.aborted) this.inventory = result;
        return result;
      });
      const [, { targets }] = await Promise.all([detail, inventory]);
      if (signal.aborted) return false;
      if (!this.snapshot) {
        this.editorStatus = 'failed';
        this.editorError = 'This permission target is unavailable.';
        return false;
      }
      this.connectors = targets;
      this.editorStatus = 'ready';
      this.acceptSnapshot();
      return true;
    } catch (error) {
      if (signal.aborted) return false;
      if (error instanceof DOMException && error.name === 'AbortError') return false;
      this.stale = error instanceof HttpError && error.status === 404;
      this.editorStatus = 'failed';
      this.editorError = this.stale ? changedGroup : error instanceof AuthenticationRequiredError
        ? 'Sign in again to load permissions.'
        : 'Permission data could not be loaded. Try again.';
      return false;
    }
  };

  protected async persist(): Promise<boolean> {
    const { recipient } = this;
    try {
      await this.api.patchGroupConnectors(recipient, { operation: 'patch_connectors', ...this.selectedChanges });
    } catch (error) {
      if (this.disposed) return false;
      this.stale = groupConflict(error) === 'group_instance_changed';
      if (!this.stale && !accessDenied(error)) throw error;
      this.snapshot = undefined;
      this.acceptSnapshot();
      this.editorStatus = 'failed';
      this.editorError = this.stale ? changedGroup : 'Access lost. Permission changes were not saved.';
      return false;
    }
    if (this.disposed) return false;
    this.snapshot = undefined;
    this.acceptSnapshot();
    const refreshed = await this.loadSelection();
    if (!this.disposed && !refreshed && this.editorError) this.editorError = 'Permissions were saved. ' + this.editorError;
    return refreshed;
  }

  removeUnavailableConnectorGrants = (connectorId: string): void => {
    if (!this.unavailableGrantedConnectorIds.includes(connectorId)) return;
    this.setConnectorPermission(connectorId, false);
  };

  setConnectorPermission = (connectorId: string, checked: boolean): void => {
    if (!this.editable) return;

    const target = this.connectors.find((connector) => connector.id === connectorId);
    if (checked && (!target || isSdkGrant(connectorId))) return;

    const independentTools = target && (target.personal || isSdkGrant(connectorId));
    const removeCapabilities = !checked && !independentTools;
    if (removeCapabilities && this.expandedConnectorId === connectorId) {
      this.expandedConnectorId = null;
    }

    this.setAccess(connectorId, checked);
    if (removeCapabilities) {
      this.restoreCapabilities(this.capabilities.filter((ref) => ref.connectorId !== connectorId));
    }
  };

  private setAccess(id: string, checked: boolean): void {
    if (checked) this.selectedConnectorIds.add(id);
    else this.selectedConnectorIds.delete(id);
  }

  syncConnectorAccess(id: string): void {
    if (!this.editable) return;
    if (!isSdkGrant(id) && !this.connectors.find((connector) => connector.id === id)?.personal) {
      this.setAccess(id, this.grantedCapabilityCount(id) > 0);
    }
  }

  hasConnectorAccess(id: string): boolean {
    return isSdkGrant(id) ? this.grantedCapabilityCount(id) > 0 : this.selectedConnectorIds.has(id);
  }

  inactiveCapabilityGrants = (connector: ConnectorPermissionTarget): GroupPermissionCapabilityRef[] => {
    if (!connector.personal && !isSdkGrant(connector.id)) return [];
    return this.unavailableFor(connector).filter((item) => !connector.personal || item.kind === 'tool');
  };

}
