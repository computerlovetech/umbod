import { untrack } from 'svelte';
import type { WorkspaceScope } from '#lib/workspace/workspace-scope.svelte.js';
import { ActivityState } from '#lib/dashboard/activity/activity-state.svelte.js';
import type { ActivityApi, ActivityScope } from '#lib/dashboard/activity/domain/activity-api.js';

export class DashboardActivityState {
  private owned = $state.raw<{ key: string; version: number; scope: ActivityScope; activity: ActivityState }>();
  private started = $state(false);
  checking = $state(false);
  private validationRevision = 0;

  constructor(private readonly createApi: (scope: ActivityScope) => ActivityApi, private readonly workspace: WorkspaceScope) {}

  get activity(): ActivityState | undefined {
    return this.owned?.key === this.currentIdentity() ? this.owned.activity : undefined;
  }

  get scope(): ActivityScope {
    return this.owned?.scope ?? 'me';
  }

  get canSelectScope(): boolean {
    return this.workspace.access.adminAccess === 'allowed' && this.activity?.access === 'allowed';
  }

  start = (visible: boolean): void => {
    this.started = true;
    if (!visible) this.suspend();
    else if (this.workspace.isPersonalSuspended) void this.revalidate();
  };

  observeAccount = (): void => {
    if (!this.started) return;
    const identity = this.workspace.verifiedPersonalIdentityKey;
    const version = this.workspace.access.identitySourceVersion;
    const administrator = this.workspace.access.adminAccess === 'allowed';
    const suspended = this.workspace.isPersonalSuspended;
    const checking = this.checking;
    untrack((): void => {
      if (this.owned && (this.owned.version !== version || (this.scope === 'admin' && !administrator)
        || (!suspended && this.owned.key !== `${this.scope}:${identity}`))) {
        this.clearSession();
      }
      if (checking || suspended) this.owned?.activity.suspend();
      else if (identity) this.loadScope(this.scope);
    });
  };

  selectScope = (scope: ActivityScope): void => {
    if (this.canSelectScope && scope !== this.scope) this.loadScope(scope);
  };

  private loadScope(scope: ActivityScope): void {
    if (!this.owned || this.scope !== scope) {
      this.clearSession();
      const key = `${scope}:${this.workspace.verifiedPersonalIdentityKey}`;
      const version = this.workspace.access.identitySourceVersion;
      this.owned = { key, version, scope, activity: new ActivityState(this.createApi(scope), key, this.currentIdentity) };
    }
    void this.owned.activity.refresh();
  }

  private clearSession(): void {
    this.owned?.activity.dispose();
    this.owned = undefined;
  }

  private currentIdentity = (): string => {
    if (!this.started || this.checking || this.owned?.version !== this.workspace.access.identitySourceVersion) return '';
    if (this.scope === 'admin' && this.workspace.access.adminAccess !== 'allowed') return '';
    const identity = this.workspace.verifiedPersonalIdentityKey;
    return identity ? `${this.scope}:${identity}` : '';
  };

  observeVisibility = (visible: boolean): void => {
    if (!this.started) return;
    if (visible) void this.revalidate();
    else this.suspend();
  };

  private suspend(): number {
    this.checking = true;
    this.owned?.activity.suspend();
    return ++this.validationRevision;
  }

  revalidate = async (): Promise<void> => {
    if (!this.started) return;
    const revision = this.suspend();
    if (this.workspace.isPersonalSuspended) await this.workspace.refreshPersonal();
    else await this.workspace.access.load();
    if (revision === this.validationRevision) this.checking = false;
  };

  dispose = (): void => {
    this.validationRevision++;
    this.started = false;
    this.clearSession();
  };
}
