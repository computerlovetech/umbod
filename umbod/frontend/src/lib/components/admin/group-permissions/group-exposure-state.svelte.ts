import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { ConnectorPermissionTarget, GroupExposureChange } from '#lib/admin/group-permissions.js';
import type { GroupExposureView, GroupPermissionTarget, GroupTargetGrants } from '#lib/admin/permission-targets.js';
import { ExposureEditor, type ExposureRow } from './exposure-editor.svelte';
import { accessDenied, changedGroup, groupConflict } from './group-errors';
import type { GroupPermissionsLoader } from './group-permissions-loader';

type Provider = GroupExposureView['providers'][number];
type ExposureApi = Pick<GroupTargetGrants, 'groupExposure' | 'patchGroupExposure' | 'patchGroupConnectors'>;

function providerDraft(provider: Provider): string {
  return provider.key + ':' + provider.revision;
}

export class GroupExposureState extends ExposureEditor<string> {
  readonly scope = 'group';
  readonly editable = true;
  private readonly controller = new AbortController();
  private view = $state.raw<GroupExposureView>();
  private inventory = $state.raw<ConnectorPermissionTarget[]>([]);
  private blocked = $state(false);
  loading = $state(false);
  ready = $derived(!!this.view);
  dirty = $derived(this.drafts.size > 0);
  canEdit = $derived(this.ready && !this.saving && !this.loading && !this.blocked);
  canSave = $derived(this.canEdit && this.dirty);
  retryable = $derived(!this.ready && !this.loading && !this.blocked);
  private providers = $derived(this.view?.providers.filter((provider) => provider.group_overrides) ?? []);
  builtIns = $derived(this.providers.map((provider): ExposureRow => ({
    icon: { kind: 'builtin', provider: provider.name },
    id: provider.key, name: provider.display_name, modes: provider.modes,
    defaultMode: provider.default_mode, ...this.choice(providerDraft(provider), provider.mode)
  })));
  targets = $derived.by((): ExposureRow[] => this.inventory.flatMap((target): ExposureRow[] => {
    const key = 'connector:' + target.id;
    const mode = this.view?.overrides.find((item) => item.provider_key === key)?.mode ?? 'inherit';
    if (!target.capabilities.some((item) => item.kind === 'tool') && mode === 'inherit') return [];
    return [{
      icon: { kind: 'connector', url: target.iconUrl },
      id: target.id, name: target.displayName, directOnly: target.directOnly,
      defaultMode: target.exposure.default_mode, ...this.choice(key, mode)
    }];
  }));
  overrides = $derived([...this.builtIns, ...this.targets].filter((row) => row.mode !== 'inherit'));

  constructor(
    private readonly recipient: GroupPermissionTarget,
    private readonly api: ExposureApi,
    private readonly loader: Pick<GroupPermissionsLoader, 'loadAssignableTargets'>
  ) {
    super();
    void this.load();
  }

  discard = (): void => {
    if (this.saving) return;
    this.drafts.clear();
    if (this.ready) this.message = '';
  };

  retry = (): void => {
    if (this.retryable) void this.load();
  };

  private async load(prefix = ''): Promise<void> {
    const { signal } = this.controller;
    this.loading = true;
    try {
      const inventory = await this.loader.loadAssignableTargets(signal);
      if (signal.aborted) return;
      const view = await this.api.groupExposure(this.recipient, signal);
      if (signal.aborted) return;
      this.inventory = inventory;
      this.view = view;
      this.message = '';
      for (const key of this.drafts.keys()) {
        const provider = this.providers.find((item) => providerDraft(item) === key);
        if (!provider || provider.mode === this.drafts.get(key)) this.drafts.delete(key);
      }
    } catch (error) {
      if (signal.aborted) return;
      this.view = undefined;
      this.inventory = [];
      this.blocked = error instanceof HttpError && error.status === 404;
      if (this.blocked || accessDenied(error)) this.drafts.clear();
      this.message = prefix + (this.blocked ? changedGroup : 'Could not load tool exposure.');
    } finally {
      if (!signal.aborted) this.loading = false;
    }
  }

  private changes(): GroupExposureChange[] {
    return this.inventory.flatMap(({ id, exposure }) => {
      const mode = this.drafts.get('connector:' + id);
      return mode ? [{ connector_id: id, expected_revision: exposure.revision, mode }] : [];
    });
  }

  save = async (): Promise<void> => {
    if (!this.canSave) return;
    const { signal } = this.controller;
    const completed: string[] = [];
    let current: Provider | undefined;
    const exposures = this.changes();
    this.saving = true;
    this.message = '';
    try {
      if (exposures.length) {
        await this.api.patchGroupConnectors(this.recipient, {
          operation: 'patch_connectors', connectors: [], capabilities: [], exposures
        }, signal);
        if (signal.aborted) return;
        completed.push('Connectors');
        for (const item of exposures) this.drafts.delete('connector:' + item.connector_id);
      }
      for (const provider of this.providers) {
        const mode = this.drafts.get(providerDraft(provider));
        if (!mode) continue;
        current = provider;
        await this.api.patchGroupExposure(this.recipient, {
          provider_key: provider.key, mode, expected_revision: provider.revision
        }, signal);
        if (signal.aborted) return;
        completed.push(provider.display_name);
        this.drafts.delete(providerDraft(provider));
      }
      await this.load('Saved: ' + completed.join(', ') + '. ');
    } catch (error) {
      if (signal.aborted) return;
      const prefix = completed.length ? 'Saved: ' + completed.join(', ') + '. ' : '';
      const conflict = groupConflict(error);
      if (conflict === 'group_instance_changed' || accessDenied(error)) {
        this.drafts.clear();
        this.blocked = true;
        this.view = undefined;
        this.inventory = [];
        this.message = prefix + (conflict ? changedGroup : 'Access lost. Remaining changes were not saved.');
        return;
      }
      if (conflict === 'tool_exposure_revision_conflict') {
        if (current) this.drafts.delete(providerDraft(current));
        else for (const item of exposures) this.drafts.delete('connector:' + item.connector_id);
      }
      if (completed.length || conflict) {
        await this.load(prefix);
        if (!this.ready || signal.aborted) return;
      }
      const label = current?.display_name ?? 'Connectors';
      this.message = prefix + label + (conflict ? ': Changed elsewhere. Review the refreshed modes.' : ': Could not save changes.');
    } finally {
      if (!signal.aborted) this.saving = false;
    }
  };

  dispose = (): void => {
    this.controller.abort();
    this.blocked = true;
  };
}
