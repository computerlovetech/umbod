import type { BindingReviews } from '#lib/admin/sdk-connectors/port.js';
import { BrowserDecisionMarkers } from '#lib/components/standalone-setup/decision-markers.js';
import { BindingSaveState } from './binding-save-state.svelte.js';
import type { SdkConfigurationState, PreparedConfiguration } from './sdk-configuration-state.svelte.js';
import { targetChanges, type EditorStep } from './target-editors.js';

const configurationStep = { kind: 'configuration', label: 'Configuration' } as const;
const summaryStep = { kind: 'configuration', label: 'Setup summary' } as const;
type Step = typeof configurationStep | EditorStep | typeof summaryStep;

export class SdkConfigurationWizardState {
  readonly bindings: BindingSaveState;
  #session = new AbortController();
  #committed = $state(false);

  #requested = $state<Step['kind']>('configuration');
  #saving = $state(false);
  #keepUnsaved = $state(false);
  #refreshing = $state(false);
  #refreshFailed = $state(false);

  constructor(
    readonly configuration: SdkConfigurationState,
    readonly editors: readonly EditorStep[],
    private readonly refreshWorkspace: () => Promise<boolean>,
    private readonly runtimeLoading: () => boolean,
    reviews: BindingReviews
  ) {
    const id = configuration.connector.id;
    this.bindings = new BindingSaveState(id, reviews, new BrowserDecisionMarkers(`umbod:binding-review:${id}:`));
  }

  get steps(): readonly Step[] {
    const visible = this.editors.filter(({ editor }) => editor.visible);
    if (this.configuration.fields.length) return [configurationStep, ...visible];
    return visible.length ? visible : [summaryStep];
  }

  get current(): EditorStep | undefined { return this.editors.find(({ kind }) => kind === this.step.kind); }

  get step(): Step { return this.steps.find(({ kind }) => kind === this.#requested) ?? this.steps[0]; }
  get canGoBack(): boolean { return this.step !== this.steps[0]; }
  get hasNext(): boolean { return this.step !== this.steps.at(-1); }
  get committed(): boolean { return this.#committed; }
  get saving(): boolean { return this.#saving; }
  get busy(): boolean { return this.#saving || this.#refreshing || this.configuration.savingDisabled || this.editors.some(({ editor }) => editor.busy); }
  get savedConfiguration(): boolean {
    return !this.configuration.changed && !this.editors.some(({ editor }) => editor.changed);
  }

  get canTestConnection(): boolean {
    return !this.busy && !this.runtimeLoading() && this.savedConfiguration && this.configuration.snapshot?.connection_test === true;
  }

  testConnection = async (): Promise<void> => {
    if (!this.canTestConnection) return;
    await this.configuration.testConnection();
  };

  get refreshFailed(): boolean { return this.#refreshFailed; }
  get canSkipSettings(): boolean {
    const snapshot = this.configuration.snapshot;
    return this.hasNext && this.step.kind === 'configuration' && snapshot?.configuration === null &&
      !snapshot.published && !this.configuration.edited;
  }

  skipSettings = (): void => {
    if (!this.canSkipSettings || this.busy) return;
    this.#keepUnsaved = true;
    this.#requested = this.steps[1].kind;
  };

  get mixedRemoval(): boolean {
    if (!this.configuration.snapshot?.published) return false;
    const changes = targetChanges(this.editors);
    if (!changes) return false;
    const edits = Object.values(changes.http_targets);
    return edits.includes(null) && (this.configuration.changed || edits.some((edit) => edit !== null));
  }

  get canSave(): boolean {
    return !this.mixedRemoval && !this.bindings.pending && !this.bindings.uncertain && !this.busy && !this.runtimeLoading() && this.editors.every(({ editor }) => editor.valid) &&
      (!this.#keepUnsaved && this.configuration.changed || this.editors.some(({ editor }) => editor.changed));
  }

  open = (): (() => void) => {
    this.#requested = 'configuration';
    this.#keepUnsaved = false;
    this.#session = new AbortController();
    this.#saving = false;
    this.#committed = false;
    this.#refreshFailed = false;
    this.#refreshing = false;
    if (this.bindings.open()) void this.inspect();
    else if (this.configuration.snapshot && (!this.configuration.editingDisabled || this.configuration.changed)) this.#acceptSnapshot();
    else void this.reloadConfiguration();
    return () => {
      this.#session.abort();
      if (this.bindings.pending || this.bindings.uncertain || this.#saving) this.configuration.invalidate();
      else this.configuration.dispose();
      this.bindings.dismiss();
      for (const { editor } of this.editors) editor.close();
    };
  };

  back = (): void => {
    if (this.busy || !this.canGoBack) return;
    this.#requested = this.steps[this.steps.indexOf(this.step) - 1].kind;
    if (this.step.kind === 'configuration') this.#keepUnsaved = false;
  };

  reloadConfiguration = async (): Promise<void> => {
    this.#requested = 'configuration';
    if (this.#saving || this.bindings.pending || this.bindings.uncertain) return;
    this.bindings.reset();
    this.#keepUnsaved = false;
    const { signal } = this.#session;
    await this.configuration.load();
    if (!signal.aborted) this.#acceptSnapshot();
  };

  #acceptSnapshot(): void {
    const snapshot = this.configuration.snapshot;
    if (!snapshot) return;
    for (const step of this.editors) step.editor.accept(snapshot);
  }

  refreshStatus = async (): Promise<void> => {
    if (this.#refreshing) return;
    const { signal } = this.#session;
    this.#refreshing = true;
    try {
      const refreshed = await this.refreshWorkspace();
      if (!signal.aborted) this.#refreshFailed = !refreshed;
    } catch {
      if (!signal.aborted) this.#refreshFailed = true;
    } finally {
      if (!signal.aborted) this.#refreshing = false;
    }
  };

  inspect = (): Promise<void> => this.#resolve('inspect');
  confirm = (): Promise<void> => this.#resolve('approve');
  cancel = (): Promise<void> => this.#resolve('cancel');

  async #resolve(decision: 'inspect' | 'approve' | 'cancel'): Promise<void> {
    if (this.#saving) return;
    const { signal } = this.#session;
    this.#saving = true;
    try {
      const saved = decision === 'inspect'
        ? await this.bindings.inspect(signal)
        : await this.bindings.decide(decision === 'approve', signal);
      if (signal.aborted || this.bindings.uncertain) return;
      if (this.bindings.stale) this.configuration.markStale();
      if (saved || !this.configuration.snapshot) {
        this.#committed = saved;
        this.#keepUnsaved = false;
        this.#requested = 'configuration';
        await this.configuration.load(saved);
        if (signal.aborted) return;
        this.#acceptSnapshot();
        if (saved) await this.refreshStatus();
      }
    } catch (error) {
      if (!signal.aborted) this.#reject(error);
    } finally {
      if (!signal.aborted) this.#saving = false;
    }
  }

  advance = async (): Promise<void> => {
    if (this.bindings.pending || this.bindings.uncertain || this.busy || this.configuration.status !== 'ready') return;
    if (this.hasNext) {
      if (this.configuration.validate() && (!this.current || this.current.editor.valid)) {
        this.#requested = this.steps[this.steps.indexOf(this.step) + 1].kind;
      }
      return;
    }
    if (!this.canSave) return;
    const input = this.#keepUnsaved ? undefined : this.configuration.validate();
    if (!this.#keepUnsaved && !input) {
      this.#requested = 'configuration';
      return;
    }
    const { signal } = this.#session;
    this.#saving = true;
    try {
      await this.#prepare(input, signal);
    } catch (error) {
      if (!signal.aborted) this.#reject(error);
    } finally {
      if (!signal.aborted) this.#saving = false;
    }
  };

  #reject(error: unknown): void {
    this.#keepUnsaved = false;
    this.configuration.reject(error);
    if (this.configuration.status !== 'ready' || this.configuration.editingDisabled) {
      for (const { editor } of this.editors) editor.close();
    }
    this.#requested = 'configuration';
  }

  async #prepare(input: PreparedConfiguration | undefined, signal: AbortSignal): Promise<void> {
    const targets = targetChanges(this.editors);
    const snapshot = this.configuration.snapshot;
    if (!targets || !snapshot || snapshot.http_authentication.active_revision_id !== targets.expected_active_revision_id) return;
    if (this.bindings.competing()) {
      for (const { editor } of this.editors) editor.clearSecrets();
      return;
    }
    this.bindings.reset();
    this.#committed = false;
    const changes = {
      ...(input && this.configuration.changed ? { configuration: input.configuration } : {}),
      expected_revision: snapshot.revision, ...targets
    };
    for (const { editor } of this.editors) editor.clearSecrets();
    this.configuration.beginReview();
    await this.bindings.prepare(changes, signal);
  }
}
