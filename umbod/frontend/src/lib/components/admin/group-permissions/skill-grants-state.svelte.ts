import { SvelteMap } from 'svelte/reactivity';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupSkill, SkillGrantChange } from '#lib/admin/skill-grants/domain/schemas.js';
import { groupConflict, accessDenied } from './group-errors';
import type { SkillSources } from '#lib/admin/skill-sources/port.js';
import { skillKey, type SkillGrantAdapter, type SkillSnapshot } from './skill-grant-adapters.js';
import { skillGrantSources, type SkillGrantSource } from './skill-grant-sources.js';

type SkillGrantsView =
  | { kind: 'idle' }
  | { kind: 'loading'; targetId: string }
  | { kind: 'unavailable'; targetId: string }
  | { kind: 'denied'; targetId: string }
  | { kind: 'ready'; targetId: string; sources: readonly SkillGrantSource[] };

type SkillGrantNotice = 'group-changed' | 'saved-group-changed' | 'publication-changed' | 'write-failed' | 'conflict' | 'refresh-failed';

type SourceConfiguration = Readonly<{ reference: string; revision: number }>;

export class SkillGrantsState {
  private readonly configurations = new SvelteMap<string, SourceConfiguration>();
  private readonly draft = new SvelteMap<string, SkillGrantChange>();
  private configurationRequest: AbortController | null = null;
  private current = $state.raw<Readonly<SkillGrantsView>>({ kind: 'idle' });
  private request: AbortController | null = null;
  private expandedId = $state<string | null>(null);
  private snapshot = $state.raw<SkillSnapshot | null>(null);
  private gate = $state(true);

  private saving = $state(false);
  private notice = $state<SkillGrantNotice | null>(null);

  constructor(
    private readonly grants: SkillGrantAdapter,
    private readonly skillSources: Pick<SkillSources, 'list'>
  ) {}

  configurationFor(sourceId: string): SourceConfiguration | undefined { return this.configurations.get(sourceId); }

  get view(): Readonly<SkillGrantsView> { return this.current; }
  get expandedSourceId(): string | null { return this.expandedId; }
  get canEdit(): boolean { return this.current.kind === 'ready' && this.snapshot?.version != null; }
  get pending(): boolean { return this.saving; }
  get hasUnsavedChanges(): boolean { return this.draft.size > 0 || this.gate !== (this.snapshot?.access?.enabled ?? true); }
  get canSave(): boolean { return this.canEdit && !this.locked && this.hasUnsavedChanges; }
  get changeNotice(): SkillGrantNotice | null { return this.notice; }

  get groupChanged(): boolean { return this.notice === 'group-changed' || this.notice === 'saved-group-changed'; }
  get managed(): boolean { return !!this.snapshot?.access; }
  get gated(): boolean { return this.snapshot?.access?.requiresOptIn === true; }
  get enabled(): boolean { return this.gate; }
  get locked(): boolean { return this.saving || this.notice === 'conflict'; }

  setEnabled = (enabled: boolean): void => {
    if (!this.gated || !this.canEdit || this.locked) return;
    this.gate = enabled;
    this.notice = null;
  };

  statusFor(skill: Readonly<GroupSkill>): string {
    const access = this.snapshot?.access;
    if (!access) return '';
    const key = skillKey(skill);
    const inherited = access.inherited.get(key) ?? [];
    const direct = this.accessFor(skill);
    const effective = this.hasUnsavedChanges ? direct || inherited.length > 0 : access.effective.has(key);
    const status = !this.gate ? 'Disabled' : effective ? 'Effective' : 'No access';
    return [status, direct ? 'Direct' : '', inherited.length ? 'Inherited from ' + inherited.join(', ') : ''].filter(Boolean).join(' · ');
  }

  accessFor(skill: Readonly<GroupSkill>): boolean {
    const change = this.draft.get(skillKey(skill));
    return change ? change.operation === 'grant' : skill.granted;
  }

  stageAccess(targetId: string, skill: Readonly<GroupSkill>, granted: boolean): void {
    const { current } = this;
    if (!this.canEdit || this.locked || current.kind !== 'ready' || current.targetId !== targetId) return;
    if (!current.sources.find((source) => source.id === skill.source_id)?.skills.includes(skill)) return;
    const key = skillKey(skill);
    if (granted === skill.granted) this.draft.delete(key);
    else this.draft.set(key, { operation: granted ? 'grant' : 'revoke', sourceId: skill.source_id, name: skill.name });
    this.notice = null;
  }

  discardDraft = (): void => {
    if (this.pending) return;
    this.resetDraft();
    if (this.notice !== 'conflict') this.notice = null;
  };

  private resetDraft(): void {
    this.draft.clear();
    this.gate = this.snapshot?.access?.enabled ?? true;
  }

  toggleSourceExpansion(sourceId: string): void {
    if (this.current.kind !== 'ready' || !this.current.sources.some((source) => source.id === sourceId)) return;
    this.expandedId = this.expandedId === sourceId ? null : sourceId;
  }

  show(targetId: string | null): void {
    if (targetId === null) {
      this.hide();
      return;
    }
    if (this.current.kind !== 'idle' && this.current.targetId === targetId) return;
    this.hide();
    void this.load(targetId);
  }

  hide(): void {
    this.request?.abort();
    this.clearConfigurations();
    this.snapshot = null;
    this.resetDraft();
    this.request = null;
    this.expandedId = null;
    this.saving = false;
    this.notice = null;
    this.current = { kind: 'idle' };
  }

  retry = (): void => {
    if (this.current.kind === 'unavailable' && !this.groupChanged) void this.load(this.current.targetId);
  };

  reload = (): void => {
    if (this.current.kind !== 'ready' || this.notice !== 'conflict' || this.pending) return;
    const { targetId } = this.current;
    this.hide();
    this.show(targetId);
  };

  save = async (): Promise<void> => {
    const { current, snapshot } = this;
    if (!this.canSave || this.request !== null || !snapshot || snapshot.version === null || current.kind !== 'ready') return;
    const { targetId } = current;
    const request = new AbortController();
    this.request = request;
    this.saving = true;
    this.notice = null;
    try {
      const result = await this.grants.write(targetId, snapshot.version, {
        direct: snapshot.access?.direct ?? [], enabled: this.gate, changes: [...this.draft.values()]
      }, request.signal);
      if (request.signal.aborted) return;
      this.resetDraft();
      if (result) this.accept(targetId, result);
      else {
        await this.read(targetId, request.signal);
        if (!request.signal.aborted && this.current.kind !== 'ready') {
          this.notice = this.groupChanged ? 'saved-group-changed' : 'refresh-failed';
        }
      }
    } catch (error) {
      if (request.signal.aborted) return;
      if (accessDenied(error)) this.failRead(targetId, 'denied');
      else if (this.grants.refreshAfterWrite) await this.reconcileGroupFailure(error, targetId, request.signal);
      else this.notice = error instanceof HttpError && error.status === 409 ? 'conflict' : 'write-failed';
    } finally {
      if (this.request === request) {
        this.request = null;
        this.saving = false;
      }
    }
  };

  private async reconcileGroupFailure(error: unknown, targetId: string, signal: AbortSignal): Promise<void> {
    const conflict = groupConflict(error);
    if (conflict === 'group_instance_changed') {
      this.failRead(targetId, 'unavailable', 'group-changed');
      return;
    }
    if (conflict === 'publication_not_current' || (error instanceof HttpError && error.status === 404)) {
      this.notice = 'publication-changed';
      this.resetDraft();
    } else this.notice = 'write-failed';
    await this.read(targetId, signal);
  }

  private async load(targetId: string): Promise<void> {
    const request = new AbortController();
    this.request = request;
    this.current = { kind: 'loading', targetId };
    try {
      await this.read(targetId, request.signal);
    } finally {
      if (this.request === request) this.request = null;
    }
  }

  private clearConfigurations(): void {
    this.configurationRequest?.abort();
    this.configurationRequest = null;
    this.configurations.clear();
  }

  private async loadConfigurations(): Promise<void> {
    this.configurationRequest?.abort();
    const request = new AbortController();
    this.configurationRequest = request;
    try {
      const sources = await this.skillSources.list(request.signal);
      if (request.signal.aborted) return;
      this.configurations.clear();
      for (const source of sources) {
        if (source.type !== 'github') continue;
        this.configurations.set(source.id, { reference: source.config.repository_url, revision: source.configuration_version });
      }
    } catch {
      if (!request.signal.aborted) this.configurations.clear();
    } finally {
      if (this.configurationRequest === request) this.configurationRequest = null;
    }
  }

  private async read(targetId: string, signal: AbortSignal): Promise<void> {
    try {
      const result = await this.grants.read(targetId, signal);
      if (!signal.aborted) this.accept(targetId, result);
    } catch (error) {
      if (signal.aborted) return;
      if (this.grants.refreshAfterWrite && error instanceof HttpError && error.status === 404) {
        this.failRead(targetId, 'unavailable', 'group-changed');
      } else this.failRead(targetId, accessDenied(error) ? 'denied' : 'unavailable');
    }
  }

  private accept(targetId: string, result: SkillSnapshot): void {
    if (result.id !== targetId) {
      this.failRead(targetId, 'unavailable');
      return;
    }
    const sources = skillGrantSources(result.items);
    if (!sources.some((source) => source.id === this.expandedId)) this.expandedId = null;
    if (this.notice === 'refresh-failed') this.notice = null;
    this.snapshot = result;
    if (result.version === null) this.resetDraft();
    this.gate = result.access?.enabled ?? true;
    this.reconcileDraft(result.items);
    this.current = { kind: 'ready', targetId, sources };
    if (sources.length > 0) void this.loadConfigurations();
    else this.clearConfigurations();
  }

  private reconcileDraft(skills: readonly GroupSkill[]): void {
    if (!this.hasUnsavedChanges) return;
    const stored = new SvelteMap(skills.map((skill) => [skillKey(skill), skill.granted] as const));
    let allConfirmed = true;
    for (const [key, change] of this.draft) {
      const granted = stored.get(key);
      const confirmed = granted === (change.operation === 'grant');
      if (granted === undefined || confirmed) this.draft.delete(key);
      allConfirmed &&= confirmed;
    }
    if (allConfirmed && this.notice === 'write-failed') this.notice = null;
  }

  private failRead(targetId: string, kind: 'denied' | 'unavailable', notice?: 'group-changed'): void {
    if (kind === 'denied' || notice) {
      this.snapshot = null;
      this.resetDraft();
      this.clearConfigurations();
      this.notice = notice ?? null;
      this.expandedId = null;
    }
    this.current = { kind, targetId };
  }
}
