import { SvelteSet } from 'svelte/reactivity';
import { DirectorySearch } from './directory-search.svelte';
import type { PermissionTarget, PermissionTargets } from '#lib/admin/permission-targets.js';
import type { SkillSources } from '#lib/admin/skill-sources/port.js';
import type { GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import type { GroupPermissionsLoader } from './group-permissions-loader';
import { ManagedNamespaces } from './managed-namespaces.svelte';
import { ManagedExposure } from './managed-exposure.svelte';
import { ManagedConnectors } from './managed-connectors.svelte';
import { managedSkillAdapter } from './skill-grant-adapters.js';
import { SkillGrantsState } from './skill-grants-state.svelte';
import { sourceLabels, type ManagedDirectory, type ManagedEntry, type ManagedPicker } from './target-pickers.js';

export interface ManagedDependencies {
  directory: ManagedDirectory;
  api: Omit<PermissionTargets, 'catalogue'>;
  loader: Pick<GroupPermissionsLoader, 'loadConnectorInventory'>;
  sources: Pick<SkillSources, 'list'>;
}

export class ManagedSelection {
  private listed = $state.raw<readonly ManagedEntry[]>([]);
  private selected = $state.raw<ManagedEntry | null>(null);
  private readonly lifetime = new AbortController();
  readonly search: DirectorySearch | null;

  get target(): ManagedEntry | null { return this.selected; }
  get entries(): readonly ManagedEntry[] { return this.search?.entries ?? this.listed; }
  connectors = $state.raw<ManagedConnectors | null>(null);
  exposure = $state.raw<ManagedExposure | null>(null);
  namespaces = $state.raw<ManagedNamespaces | null>(null);
  skills = $state.raw<SkillGrantsState | null>(null);
  status = $state<'idle' | 'loading' | 'empty' | 'choose' | 'failed' | 'ready'>('idle');
  issue = $state('');
  private get disposed(): boolean { return this.lifetime.signal.aborted; }

  constructor(
    readonly picker: ManagedPicker,
    private readonly requested: string | null,
    private readonly tab: GroupPermissionsTab,
    private readonly dependencies: ManagedDependencies
  ) {
    this.search = 'search' in dependencies.directory ? new DirectorySearch(dependencies.directory) : null;
  }

  get busy(): boolean { return !!(this.connectors?.saving || this.skills?.pending || this.exposure?.saving || this.namespaces?.savingPermissions); }
  get dirty(): boolean { return !!(this.connectors?.hasUnsavedChanges || this.skills?.hasUnsavedChanges || this.exposure?.dirty || this.namespaces?.hasUnsavedChanges); }

  retry = async (): Promise<void> => {
    if (this.disposed || this.status === 'ready' || this.status === 'loading' || !this.picker.tabs.includes(this.tab)) return;
    if (this.search && this.status === 'idle') void this.search.search('');
    if (this.search && this.requested === null) {
      this.status = 'choose';
      return;
    }
    this.issue = '';
    this.status = 'loading';
    const { directory, api, loader, sources } = this.dependencies;
    try {
      const selection = await this.resolve(directory);
      if (this.disposed) return;
      if (selection === 'invalid') return this.fail('This permission target is unavailable.');
      this.selected = selection;
      if (!selection && this.requested === null) {
        this.status = 'empty';
        return;
      }
      if (!selection) return this.fail(`This ${this.picker.label.toLowerCase()} is unavailable.`);
      if (selection.issue) return this.fail(selection.issue);
      const label = 'labels' in directory ? await directory.labels() : sourceLabels([]);
      if (this.disposed) return;
      const target: PermissionTarget = { kind: this.picker.kind, target_id: selection.id };
      const requiresOptIn = this.picker.optIn.includes(this.tab);
      if (this.tab === 'skills') {
        this.skills = new SkillGrantsState(managedSkillAdapter(api, target, label, requiresOptIn), sources);
        this.skills.show(selection.id);
      } else if (this.tab === 'filesystem') {
        this.namespaces = new ManagedNamespaces(target, label, api, requiresOptIn);
        void this.namespaces.reload();
      } else if (this.tab === 'tool-exposure') {
        this.exposure = new ManagedExposure(target, label, api, requiresOptIn);
        void this.exposure.reload();
      } else if (this.tab === 'connectors') {
        this.connectors = new ManagedConnectors(target, label, api, loader);
        void this.connectors.retrySelection();
      }
      this.status = 'ready';
    } catch {
      if (!this.disposed) this.fail(`Couldn’t load ${this.picker.heading.toLowerCase()}.`);
    }
  };

  private async resolve(directory: ManagedDirectory): Promise<ManagedEntry | null | 'invalid'> {
    if ('exact' in directory) {
      if (!this.requested || !this.picker.valid(this.requested)) return null;
      const entry = await directory.exact(this.requested, this.lifetime.signal);
      return entry.id === this.requested ? entry : null;
    }
    const entries = await directory.list();
    if (this.disposed) return null;
    if (entries.some((entry) => !this.picker.valid(entry.id)) || new SvelteSet(entries.map((entry) => entry.id)).size !== entries.length) {
      return 'invalid';
    }
    this.listed = entries;
    return (this.requested === null ? entries[0] : entries.find((item) => item.id === this.requested)) ?? null;
  }

  private fail(issue: string): void {
    this.issue = issue;
    this.status = 'failed';
  }

  dispose = (): void => {
    this.lifetime.abort();
    this.search?.dispose();
    this.connectors?.dispose();
    this.skills?.hide();
    this.exposure?.dispose();
    this.namespaces?.dispose();
  };
}
