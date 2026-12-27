import { SvelteMap } from 'svelte/reactivity';
import type { GroupExposureChange } from '#lib/admin/group-permissions.js';
import { ToolExposureConflictError, ToolExposureRejectedError, type ExposureMode, type InternalProviders } from '#lib/admin/tool-exposure.js';
import { ProviderCatalogue, type ProviderExposure } from '../tool-exposure/provider-catalogue.svelte';
import { modeLabels, supportedModes } from '../tool-exposure/tool-exposure-state.svelte';
import type { GroupPermissionsState } from './group-permissions-state.svelte';

type Choice = GroupExposureChange['mode'];

export interface ExposureRow {
  id: string;
  name: string;
  icon: { kind: 'builtin'; provider: string } | { kind: 'connector'; url: string | undefined };
  defaultMode: ExposureMode;
  mode: Choice;
  modes?: readonly ExposureMode[];
  directOnly?: boolean;
  change: (choice: Choice) => void;
}

export function modeOptions(row: ExposureRow): { value: Choice; label: string; triggerLabel?: string }[] {
  return [
    { value: 'inherit', label: `Use default · ${modeLabels[row.defaultMode]}`, triggerLabel: modeLabels[row.defaultMode] },
    ...supportedModes(row.directOnly ? ['direct'] : row.modes)
  ];
}

export class GroupExposureState {
  private readonly drafts = new SvelteMap<ProviderExposure, Choice>();
  private readonly controller = new AbortController();
  saving = $state(false);
  message = $state('');
  dirty = $derived.by(() => this.drafts.size > 0 || this.connectors.hasUnsavedChanges);
  canEdit = $derived.by(() => !this.saving && this.connectors.editorStatus === 'ready' && this.connectors.groupInstance !== undefined);
  canSave = $derived.by(() => this.canEdit && this.dirty && (!this.connectors.hasUnsavedChanges || this.connectors.canSave));
  providers = $derived.by(() => this.catalogue.providers.filter((row) => row.provider.group_overrides));
  unavailable = $derived(this.providers.filter((row) => !row.saved));
  builtIns = $derived.by((): ExposureRow[] => this.providers.flatMap((row): ExposureRow[] => {
    if (!row.policy) return [];
    return [{
      icon: { kind: 'builtin', provider: row.provider.name },
      id: row.provider.key, name: row.provider.display_name, modes: row.provider.modes,
      defaultMode: row.policy.mode, mode: this.drafts.get(row) ?? this.savedMode(row),
      change: (choice: Choice): void => {
        if (choice === this.savedMode(row)) this.drafts.delete(row);
        else this.drafts.set(row, choice);
      }
    }];
  }));
  targets = $derived.by((): ExposureRow[] => this.connectors.connectors.flatMap((target): ExposureRow[] => {
    if (!target.exposure || (!target.capabilities.some((item) => item.kind === 'tool') && this.connectors.savedMode(target) === 'inherit')) return [];
    return [{
      icon: { kind: 'connector', url: target.iconUrl },
      id: target.id, name: target.displayName, directOnly: target.directOnly,
      defaultMode: target.directOnly ? 'direct' : target.exposure.policy.mode, mode: this.connectors.exposureMode(target),
      change: (choice: Choice): void => this.connectors.setExposure(target.id, choice)
    }];
  }));
  ready = $derived.by(() => this.catalogue.status === 'ready' && !this.unavailable.length && this.connectors.editorStatus === 'ready');
  overrides = $derived([...this.builtIns, ...this.targets].filter((row) => row.mode !== 'inherit'));

  readonly catalogue: ProviderCatalogue;

  constructor(readonly groupId: string, api: InternalProviders, readonly connectors: GroupPermissionsState) {
    this.catalogue = new ProviderCatalogue(api);
    void this.catalogue.load();
  }

  private savedMode(row: ProviderExposure): Choice {
    const groups = row.policy?.groups;
    return groups && Object.hasOwn(groups, this.groupId) ? groups[this.groupId].mode : 'inherit';
  }

  select = (row: ExposureRow, value: string): void => {
    const option = modeOptions(row).find((item) => item.value === value);
    if (!this.canEdit || !option) return;
    this.message = '';
    row.change(option.value);
  };

  reset = (): void => {
    for (const row of this.overrides) this.select(row, 'inherit');
  };

  discard = (): void => {
    if (this.saving) return;
    this.drafts.clear();
    this.connectors.discardSelectedDraft();
    this.message = '';
  };

  save = async (): Promise<void> => {
    const instance = this.connectors.groupInstance;
    if (!this.canSave || instance === undefined) return;
    this.saving = true;
    this.message = '';
    const completed: string[] = [];
    try {
      if (this.connectors.hasUnsavedChanges) {
        const saved = await this.connectors.save((): void => {
          if (this.controller.signal.aborted) return;
          this.drafts.clear();
          this.message = 'Group identity changed or could not be verified. Built-in changes were discarded.';
          void this.catalogue.load();
        });
        if (!saved || this.controller.signal.aborted) return;
        completed.push('Connectors');
      } else {
        this.connectors.clearSaveFeedback();
      }
      for (const [row, mode] of [...this.drafts]) {
        if (this.controller.signal.aborted || !row.saved) return;
        const { revision, policy } = row.saved;
        const groups = mode === 'inherit' ? { ...policy.groups } : { ...policy.groups, [this.groupId]: { mode } };
        if (mode === 'inherit') delete groups[this.groupId];
        try {
          await row.save({ operation: 'set_tool_exposure', expected_revision: revision, policy: { ...policy, groups } }, this.controller.signal, instance);
          this.drafts.delete(row);
          completed.push(row.provider.display_name);
        } catch (error) {
          if (this.controller.signal.aborted) return;
          const prefix = completed.length ? `Saved: ${completed.join(', ')}. ` : '';
          this.message = prefix + row.provider.display_name + ': ' + this.failure(row, error);
          return;
        }
      }
    } finally {
      this.saving = false;
    }
  };

  private failure(row: ProviderExposure, error: unknown): string {
    if (this.catalogue.handleAccessLoss(error)) {
      this.drafts.clear();
      return 'Access lost. Remaining changes were not saved.';
    }
    if (error instanceof ToolExposureConflictError) {
      this.drafts.delete(row);
      return 'Changed elsewhere. Review the refreshed mode and reapply your change.';
    }
    if (error instanceof ToolExposureRejectedError && error.code === 'group_instance_changed') {
      this.drafts.clear();
      this.connectors.refreshSelection();
      void this.catalogue.load();
      return 'Group identity changed. Remaining edits were discarded.';
    }
    if (error instanceof ToolExposureRejectedError && error.code === 'deployment_default_required') {
      this.drafts.clear();
      void this.catalogue.load();
      return 'Deployment default changed. Review the refreshed settings before editing again.';
    }
    if (error instanceof ToolExposureRejectedError && error.code === 'unknown_group') return 'A group is no longer registered. Reload the page.';
    return 'Could not save this provider. Try again.';
  }

  dispose = (): void => {
    this.controller.abort();
    this.catalogue.dispose();
    this.connectors.dispose();
  };
}
