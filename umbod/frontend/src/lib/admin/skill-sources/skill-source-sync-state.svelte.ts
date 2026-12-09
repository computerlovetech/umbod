import { SvelteMap } from 'svelte/reactivity';
import type { PublishedSkillSource, SkillSourcePreview, SkillSourceSyncStatus } from './domain/sync-schemas.js';
import type { InterpretSkillSourceSyncError, SkillSourceSyncFailure, SyncAccessLoss } from './skill-source-sync-errors.js';
import type { SkillSourceSync } from './sync-port.js';

type SyncTarget = Readonly<{ id: string; revision: number }>;
type SyncMutation = 'preview' | 'publish';
type SyncOperation = 'status' | SyncMutation;
type SyncIssue = Exclude<SkillSourceSyncFailure, SyncAccessLoss>;

type SyncView = Readonly<{
  active: boolean;
  status: SkillSourceSyncStatus | null;
  candidate: SkillSourcePreview | null;
  pending: SyncOperation | null;
  issue: SyncIssue | null;
  uncertain: boolean;
  lastConfirmed: boolean;
  configurationChanged: boolean;
  removesAll: boolean;
  unchanged: boolean;
  previewAvailable: boolean;
  canPreview: boolean;
  canPublish: boolean;
}>;

function publishedVersion(status: SkillSourceSyncStatus): number {
  return status.published.kind === 'published' ? status.published.publication_version : 0;
}

function matchesCandidate(published: PublishedSkillSource, candidate: SkillSourcePreview): boolean {
  return published.configuration_version === candidate.configuration_version
    && published.publication_version > candidate.publication_version
    && published.commit_id === candidate.commit_id
    && published.skill_count === candidate.skill_count;
}

export class SkillSourceSyncState {
  #target = $state.raw<(SyncTarget & { readonly prepare: boolean }) | null>(null);
  #status = $state.raw<SkillSourceSyncStatus | null>(null);
  #candidate = $state.raw<SkillSourcePreview | null>(null);
  #statusPending = $state(false);
  readonly #mutations = new SvelteMap<string, SyncMutation>();
  #issue = $state<SyncIssue | null>(null);
  #needsStatus = $state(false);
  #uncertain = $state(false);
  #disposed = false;

  constructor(
    private readonly api: SkillSourceSync,
    private readonly interpret: InterpretSkillSourceSyncError,
    private readonly onAccessLoss: (access: SyncAccessLoss) => void
  ) {}

  readonly view = $derived.by((): SyncView => {
    const active = this.#target !== null;
    const configurationChanged = this.#status !== null && this.#status.configuration_version !== this.#target?.revision;
    const published = this.#status?.published;
    const candidate = this.#candidate;
    const unchanged = published?.kind === 'published' && candidate !== null
      && published.configuration_version === candidate.configuration_version && published.commit_id === candidate.commit_id
      && Object.values(candidate.diff).every((changes) => changes.length === 0);
    const removesAll = published?.kind === 'published' && published.skill_count > 0
      && (this.#candidate?.skill_count === 0 || this.#candidate?.diff.removed.length === published.skill_count);
    const previewAvailable = active && this.#status !== null && !this.#needsStatus && !configurationChanged;
    const mutation = this.#target ? this.#mutations.get(this.#target.id) : undefined;
    const pending = mutation ?? (this.#statusPending ? 'status' : null);
    const canPreview = previewAvailable && pending === null;
    return {
      active, configurationChanged, removesAll, unchanged, previewAvailable, canPreview,
      status: this.#status, candidate: this.#candidate, pending,
      issue: this.#issue, uncertain: this.#uncertain, lastConfirmed: this.#needsStatus || this.#uncertain,
      canPublish: canPreview && this.#candidate !== null
    };
  });

  select = (target: SyncTarget | null, prepare = false): void => {
    if (this.#disposed || (this.#target?.id === target?.id && this.#target?.revision === target?.revision)) return;
    const previousStatus = target && this.#target?.id === target.id ? this.#status : null;
    this.#target = target ? { ...target, prepare } : null;
    this.#clear();
    this.#status = previousStatus;
    this.#needsStatus = target !== null;
    this.#loadSelection();
  };

  preparePreview = async (): Promise<void> => {
    const target = this.#target;
    if (!target || this.view.pending) return;
    if (!this.view.canPreview) await this.checkStatus();
    if (target === this.#target) await this.preview();
  };

  checkStatus = async (): Promise<void> => {
    const target = this.#target;
    if (!target || this.view.pending) return;
    this.#candidate = null;
    this.#needsStatus = true;
    await this.#run(target, 'status', () => this.api.getSyncStatus(target.id), (status) => {
      this.#status = status;
      this.#needsStatus = false;
      this.#uncertain = false;
    });
  };

  preview = async (): Promise<void> => {
    const target = this.#target;
    const status = this.#status;
    if (!target || !status || !this.view.canPreview) return;
    await this.#run(target, 'preview', () => this.api.preview(target.id, { expected_configuration_version: target.revision }), (candidate) => {
      if (candidate.configuration_version !== target.revision || candidate.publication_version !== publishedVersion(status)) {
        this.#fail('preview', 'stale_preview');
        return;
      }
      this.#candidate = candidate;
    });
  };

  publish = async (): Promise<boolean> => !this.view.removesAll && await this.#publish();

  publishRemoval = async (): Promise<boolean> => this.view.removesAll && await this.#publish();

  dispose = (): void => {
    this.select(null);
    this.#disposed = true;
  };

  async #publish(): Promise<boolean> {
    const target = this.#target;
    const candidate = this.#candidate;
    if (!target || !candidate || !this.view.canPublish) return false;
    let confirmed = false;
    await this.#run(target, 'publish', () => this.api.publish(target.id, candidate.candidate_id), (published) => {
      this.#candidate = null;
      if (!matchesCandidate(published, candidate)) {
        this.#fail('publish', 'unavailable');
        return;
      }
      this.#status = { configuration_version: target.revision, published };
      confirmed = true;
    });
    return confirmed;
  }

  #loadSelection(): void {
    if (this.#target) void (this.#target.prepare ? this.preparePreview() : this.checkStatus());
  }

  #clear(): void {
    this.#status = null;
    this.#candidate = null;
    this.#statusPending = false;
    this.#issue = null;
    this.#needsStatus = false;
    this.#uncertain = false;
  }

  #fail(operation: SyncOperation, issue: SyncIssue): void {
    this.#issue = issue;
    if (issue === 'source_not_found') this.#status = null;
    if (operation === 'publish' || issue === 'stale_preview' || issue === 'candidate_not_pending' || issue === 'source_not_found') {
      this.#candidate = null;
      this.#needsStatus = true;
    }
    const unconfirmed = issue === 'unavailable' || issue === 'storage_unavailable';
    if (operation === 'preview' && unconfirmed) this.#candidate = null;
    if (operation === 'publish' && unconfirmed) this.#uncertain = true;
  }

  async #run<T>(target: SyncTarget, operation: SyncOperation, send: () => Promise<T>, apply: (result: T) => void): Promise<void> {
    if (operation === 'status') this.#statusPending = true;
    else this.#mutations.set(target.id, operation);
    this.#issue = null;
    try {
      const result = await send();
      if (target === this.#target) apply(result);
    } catch (error) {
      if (this.#disposed) return;
      const failure = this.interpret(error);
      if (failure === 'signin' || failure === 'forbidden') {
        this.dispose();
        this.onAccessLoss(failure);
      } else if (target === this.#target) this.#fail(operation, failure);
    } finally {
      if (operation === 'status') {
        if (target === this.#target) this.#statusPending = false;
      } else {
        this.#mutations.delete(target.id);
        if (target !== this.#target && target.id === this.#target?.id) this.#loadSelection();
      }
    }
  }
}
