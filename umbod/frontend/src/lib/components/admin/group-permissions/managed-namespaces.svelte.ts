import { SvelteMap } from 'svelte/reactivity';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import {
  effectiveAccess, type NamespaceLevel, type PermissionTarget, type PermissionTargets,
  type ReplaceTargetFilesystemGrantsInput, type TargetFilesystemGrantView
} from '#lib/admin/permission-targets.js';
import { accessLabels, isNamespaceLevel, type NamespaceAccessRow } from '../filesystem/namespace-access.js';
import { matchesSnapshot, saveFeedback } from './permission-presentation.js';
import type { SourceLabel } from './target-pickers.js';

export class ManagedNamespaces {
  readonly writePolicy = 'replace';
  private snapshot = $state.raw<TargetFilesystemGrantView>();
  private readonly drafts = new SvelteMap<string, NamespaceLevel>();
  private gate = $state(false);
  private nodeShares = $state(false);
  private disposed = $state(false);
  private loading = $state(false);
  private saving = $state(false);
  private message = $state('');

  constructor(
    private readonly target: PermissionTarget,
    private readonly label: SourceLabel,
    private readonly api: Pick<PermissionTargets, 'filesystemGrants' | 'replaceFilesystemGrants'>,
    readonly requiresOptIn: boolean
  ) {}

  get enabled(): boolean { return this.gate; }
  get nodeShareControl(): boolean { return this.snapshot?.node_share_control === true; }
  get nodeSharesEnabled(): boolean { return this.nodeShares; }
  get editable(): boolean { return this.snapshot?.can_edit === true; }
  get ready(): boolean { return !!this.snapshot; }
  get busy(): boolean { return this.loading || this.saving; }
  get savingPermissions(): boolean { return this.saving; }
  get error(): string { return this.message; }
  get canAssignAccess(): boolean { return this.editable && !this.busy && !this.message && !this.disposed; }
  get hasUnsavedChanges(): boolean {
    return !!this.snapshot && (
      this.gate !== this.snapshot.enabled || this.nodeShares !== this.snapshot.node_shares_enabled || this.drafts.size > 0
    );
  }
  get canSavePermissions(): boolean { return this.canAssignAccess && this.hasUnsavedChanges; }
  get permissionFeedback(): ReturnType<typeof saveFeedback> { return saveFeedback(this.saving, this.hasUnsavedChanges, this.message || null); }

  namespaces = $derived<readonly NamespaceAccessRow[]>(this.snapshot?.namespaces.map((row) => {
    const direct = this.drafts.get(row.namespace_id) ?? row.direct;
    const effective = effectiveAccess(this.gate, direct, row.inherited);
    return {
      id: row.namespace_id, name: row.name, description: row.description, direct,
      evidence: {
        inherited: row.inherited.map((source) => this.label(source) + ': ' + accessLabels[source.access]).join(' · '),
        effective: accessLabels[effective]
      }
    };
  }) ?? []);

  setEnabled = (enabled: boolean): void => {
    if (this.requiresOptIn && this.canAssignAccess) this.gate = enabled;
  };

  setNodeSharesEnabled = (enabled: boolean): void => {
    if (this.nodeShareControl && this.canAssignAccess) this.nodeShares = enabled;
  };

  stageAccess = (id: string, value: string): void => {
    if (!this.canAssignAccess || !isNamespaceLevel(value)) return;
    const row = this.snapshot?.namespaces.find((entry) => entry.namespace_id === id);
    if (!row) return;
    if (value === row.direct) this.drafts.delete(id);
    else this.drafts.set(id, value);
  };

  discard = (): void => {
    if (this.busy || !this.snapshot || this.disposed) return;
    this.resetDraft(this.snapshot);
  };

  private resetDraft(view: TargetFilesystemGrantView): void {
    this.gate = view.enabled;
    this.nodeShares = view.node_shares_enabled;
    this.drafts.clear();
  }

  private accept(view: TargetFilesystemGrantView): void {
    if (this.disposed) return;
    if (!matchesSnapshot(view, this.target, this.requiresOptIn)) {
      this.message = 'This permission target is unavailable.';
      return;
    }
    this.snapshot = view;
    this.resetDraft(view);
    this.message = '';
  }

  reload = async (): Promise<void> => {
    if (this.disposed || this.busy || (this.ready && !this.message)) return;
    this.loading = true;
    try {
      this.accept(await this.api.filesystemGrants(this.target));
    } catch {
      if (!this.disposed) this.message = 'Could not load shared namespaces.';
    } finally {
      this.loading = false;
    }
  };

  savePermissions = async (): Promise<void> => {
    if (!this.canSavePermissions || !this.snapshot) return;
    this.saving = true;
    const direct = this.namespaces.flatMap(({ id, direct }): ReplaceTargetFilesystemGrantsInput['direct'] =>
      direct === 'none' ? [] : [{ namespace_id: id, access: direct }]
    );
    try {
      this.accept(await this.api.replaceFilesystemGrants(this.target, {
        expected_etag: this.snapshot.etag, enabled: this.gate, node_shares_enabled: this.nodeShares, direct
      }));
    } catch (error) {
      if (this.disposed) return;
      this.message = error instanceof HttpError && error.status === 409
        ? 'Filesystem access or memberships changed.'
        : 'Could not confirm the save.';
    } finally {
      this.saving = false;
    }
  };

  dispose = (): void => {
    this.disposed = true;
    this.snapshot = undefined;
    this.drafts.clear();
  };
}
