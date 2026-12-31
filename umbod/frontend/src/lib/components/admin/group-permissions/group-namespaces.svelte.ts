import { SvelteMap } from 'svelte/reactivity';
import type { GroupFilesystemView, GroupFilesystemPatch, GroupPermissionTarget, GroupTargetGrants } from '#lib/admin/permission-targets.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { isNamespaceLevel, type NamespaceAccessRow } from '../filesystem/namespace-access.js';
import { accessDenied, changedGroup, groupConflict } from './group-errors';
import { saveFeedback } from './permission-presentation';

type FilesystemApi = Pick<GroupTargetGrants, 'groupFilesystem' | 'patchGroupFilesystem'>;

export class GroupNamespaces {
  private readonly controller = new AbortController();
  private readonly drafts = new SvelteMap<string, GroupFilesystemPatch>();
  private view = $state.raw<GroupFilesystemView>();
  private loading = $state(false);
  private stale = $state(false);
  error = $state('');
  permissionError = $state('');
  savingPermissions = $state(false);
  reloadConfirmation = $state(false);
  needsReload = $state(false);
  readonly writePolicy = 'patch';
  busy = $derived(this.loading || this.savingPermissions);
  canOpenEditor = $derived(!this.busy && !this.stale);
  canAssignAccess = $derived(this.canOpenEditor && !this.needsReload && !!this.view?.can_edit);
  hasUnsavedChanges = $derived(this.drafts.size > 0);
  canSavePermissions = $derived(this.canAssignAccess && this.hasUnsavedChanges);
  permissionFeedback = $derived(saveFeedback(this.savingPermissions, this.hasUnsavedChanges, this.permissionError || this.error || null));
  namespaces = $derived<readonly NamespaceAccessRow[]>(this.view?.namespaces.map(({ namespace_id, name, description, direct }) => ({
    id: namespace_id, name, description, direct: this.drafts.get(namespace_id)?.access ?? direct
  })) ?? []);

  constructor(private readonly recipient: GroupPermissionTarget, private readonly api: FilesystemApi) {}

  stageAccess(id: string, access: string): void {
    if (!this.canAssignAccess || !isNamespaceLevel(access)) return;
    const entry = this.view?.namespaces.find((entry) => entry.namespace_id === id);
    if (!entry) return;
    if (access === entry.direct) this.drafts.delete(id);
    else this.drafts.set(id, {
      operation: 'set_namespace_access', resource: { kind: 'filesystem_namespace', namespace_id: id },
      access, expected_revision: entry.revision
    });
    this.permissionError = '';
  }

  requestReload = (): void => {
    if (!this.canOpenEditor) return;
    if (this.hasUnsavedChanges) this.reloadConfirmation = true;
    else void this.load();
  };

  resolveReload(decision: 'cancel' | 'discard'): void {
    if (!this.reloadConfirmation || !this.canOpenEditor) return;
    this.reloadConfirmation = false;
    if (decision === 'discard') {
      this.drafts.clear();
      void this.load();
    }
  }

  async load(): Promise<void> {
    if (!this.canOpenEditor || this.hasUnsavedChanges) return;
    this.permissionError = '';
    await this.refresh('');
  }

  private async refresh(prefix: string): Promise<void> {
    const { signal } = this.controller;
    this.loading = true;
    this.error = '';
    try {
      const view = await this.api.groupFilesystem(this.recipient, signal);
      if (signal.aborted) return;
      this.view = view;
      if (!view.can_edit) this.drafts.clear();
      this.needsReload = [...this.drafts].some(([id, patch]) =>
        view.namespaces.find((row) => row.namespace_id === id)?.revision !== patch.expected_revision);
    } catch (error) {
      if (signal.aborted) return;
      this.view = undefined;
      this.stale = error instanceof HttpError && error.status === 404;
      if (this.stale || accessDenied(error)) this.drafts.clear();
      this.error = prefix + (this.stale ? changedGroup : 'Could not load shared namespaces.');
    } finally {
      if (!signal.aborted) this.loading = false;
    }
  }

  savePermissions = async (): Promise<void> => {
    if (!this.canSavePermissions) return;
    const { signal } = this.controller;
    this.savingPermissions = true;
    this.permissionError = '';
    let saved = 0;
    try {
      for (const [id, patch] of [...this.drafts]) {
        await this.api.patchGroupFilesystem(this.recipient, patch, signal);
        if (signal.aborted) return;
        this.drafts.delete(id);
        saved++;
      }
      await this.refresh('Permissions were saved. ');
    } catch (error) {
      if (signal.aborted) return;
      const prefix = saved ? saved + ' namespace changes saved. ' : '';
      this.stale = groupConflict(error) === 'group_instance_changed';
      if (this.stale || accessDenied(error)) {
        this.drafts.clear();
        this.view = undefined;
        this.error = prefix + (this.stale ? changedGroup : 'Access lost. Remaining changes were not saved.');
        return;
      }
      if (saved) await this.refresh(prefix);
      if (signal.aborted) return;
      this.needsReload ||= error instanceof HttpError && error.status === 409;
      this.permissionError = prefix + (this.needsReload
        ? 'Namespace access changed. Reload and review before trying again.'
        : 'Could not save namespace access. Unsaved changes remain.');
    } finally {
      if (!signal.aborted) this.savingPermissions = false;
    }
  };

  dispose = (): void => {
    this.controller.abort();
    this.stale = true;
    this.view = undefined;
    this.drafts.clear();
  };
}
