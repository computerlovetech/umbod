import { SvelteMap } from 'svelte/reactivity';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupSkill } from '#lib/admin/skill-grants/domain/schemas.js';
import type { GroupSkillGrants } from '#lib/admin/skill-grants/port.js';
import type { SkillSources } from '#lib/admin/skill-sources/port.js';
import { skillGrantSources, type SkillGrantSource } from './skill-grant-sources.js';

type SkillGrantsView =
  | { kind: 'idle' }
  | { kind: 'loading'; groupId: string }
  | { kind: 'unavailable'; groupId: string }
  | { kind: 'denied'; groupId: string }
  | { kind: 'ready'; groupId: string; sources: readonly SkillGrantSource[] };

function accessDenied(error: unknown): boolean {
  return error instanceof AuthenticationRequiredError || (error instanceof HttpError && [401, 403].includes(error.status));
}

type SkillGrantNotice = 'group-changed' | 'publication-changed' | 'write-failed';

type SourceConfiguration = Readonly<{ reference: string; revision: number }>;

export class SkillGrantsState {
  private readonly configurations = new SvelteMap<string, SourceConfiguration>();
  private configurationRequest: AbortController | null = null;
  private current = $state.raw<Readonly<SkillGrantsView>>({ kind: 'idle' });
  private request: AbortController | null = null;
  private expandedId = $state<string | null>(null);
  private instance = $state<string | null>(null);
  private saving = $state(false);
  private notice = $state<SkillGrantNotice | null>(null);

  constructor(private readonly grants: GroupSkillGrants, private readonly skillSources: Pick<SkillSources, 'list'>) {}

  configurationFor(sourceId: string): SourceConfiguration | undefined { return this.configurations.get(sourceId); }

  get view(): Readonly<SkillGrantsView> { return this.current; }
  get expandedSourceId(): string | null { return this.expandedId; }
  get canEdit(): boolean { return this.instance !== null; }
  get pending(): boolean { return this.saving; }
  get changeNotice(): SkillGrantNotice | null { return this.notice; }

  toggleSourceExpansion(sourceId: string): void {
    if (this.current.kind !== 'ready' || !this.current.sources.some((source) => source.id === sourceId)) return;
    this.expandedId = this.expandedId === sourceId ? null : sourceId;
  }

  show(groupId: string | null): void {
    if (groupId === null) {
      this.hide();
      return;
    }
    if (this.current.kind !== 'idle' && this.current.groupId === groupId) return;
    this.hide();
    void this.load(groupId);
  }

  hide(): void {
    this.request?.abort();
    this.clearConfigurations();
    this.request = null;
    this.expandedId = null;
    this.instance = null;
    this.saving = false;
    this.notice = null;
    this.current = { kind: 'idle' };
  }

  retry = (): void => {
    if (this.current.kind === 'unavailable') void this.load(this.current.groupId);
  };

  change = async (groupId: string, skill: Readonly<GroupSkill>): Promise<void> => {
    const { current, instance } = this;
    if (this.request !== null || instance === null || current.kind !== 'ready' || current.groupId !== groupId) return;
    const source = current.sources.find((source) => source.id === skill.source_id);
    if (!source?.skills.includes(skill)) return;
    const request = new AbortController();
    this.request = request;
    this.saving = true;
    this.notice = null;
    try {
      const result = await this.grants.change(groupId, instance, {
        operation: skill.granted ? 'revoke' : 'grant', sourceId: skill.source_id, name: skill.name
      }, request.signal);
      if (request.signal.aborted) return;
      if (result === 'group_instance_changed') this.notice = 'group-changed';
      if (result === 'publication_not_current') this.notice = 'publication-changed';
      await this.read(groupId, request.signal, instance);
    } catch (error) {
      if (request.signal.aborted) return;
      if (accessDenied(error)) this.failRead(groupId, 'denied');
      else this.notice = 'write-failed';
    } finally {
      if (this.request === request) {
        this.request = null;
        this.saving = false;
      }
    }
  };

  private async load(groupId: string): Promise<void> {
    const request = new AbortController();
    this.request = request;
    this.current = { kind: 'loading', groupId };
    try {
      await this.read(groupId, request.signal, null);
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
        this.configurations.set(source.id, { reference: source.config.repository_url, revision: source.configuration_version });
      }
    } catch {
      if (!request.signal.aborted) this.configurations.clear();
    } finally {
      if (this.configurationRequest === request) this.configurationRequest = null;
    }
  }

  private async read(groupId: string, signal: AbortSignal, previousInstance: string | null): Promise<void> {
    try {
      const result = await this.grants.listForGroup(groupId, signal);
      if (signal.aborted) return;
      if (result.group_id !== groupId) {
        this.failRead(groupId, 'unavailable');
        return;
      }
      const sources = skillGrantSources(result.items);
      if (!sources.some((source) => source.id === this.expandedId)) this.expandedId = null;
      if (previousInstance !== null && result.groupInstance !== previousInstance) this.notice = 'group-changed';
      this.instance = result.groupInstance;
      this.current = { kind: 'ready', groupId, sources };
      if (sources.length > 0) void this.loadConfigurations();
      else this.clearConfigurations();
    } catch (error) {
      if (!signal.aborted) this.failRead(groupId, accessDenied(error) ? 'denied' : 'unavailable');
    }
  }

  private failRead(groupId: string, kind: 'denied' | 'unavailable'): void {
    this.instance = null;
    if (kind === 'denied') {
      this.clearConfigurations();
      this.notice = null;
      this.expandedId = null;
    }
    this.current = { kind, groupId };
  }
}
