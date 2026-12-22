import type { BindingReviews } from '#lib/admin/portable-connectors/port.js';
import { BrowserDecisionMarkers } from '#lib/components/standalone-setup/decision-markers.js';
import { BindingSaveState } from './binding-save-state.svelte.js';
import type { PortableConfigurationState, PreparedConfiguration } from './portable-configuration-state.svelte.js';
import { targetChanges, type EditorStep } from './target-editors.js';

const configurationStep = { kind: 'configuration', label: 'Configuration' } as const;
const summaryStep = { kind: 'configuration', label: 'Setup summary' } as const;
type Step = typeof configurationStep | EditorStep | typeof summaryStep;

function freezeCommand<T>(value: T): T {
  if (value && typeof value === 'object') {
    for (const child of Object.values(value)) freezeCommand(child);
    Object.freeze(value);
  }
  return value;
}

export class PortableConfigurationWizardState {
  readonly bindings: BindingSaveState;
  #session = new AbortController();
  #committed = $state(false);

  #requested = $state<Step['kind']>('configuration');
  #saving = $state(false);
  #refreshing = $state(false);
  #refreshFailed = $state(false);

  constructor(
    readonly configuration: PortableConfigurationState,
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
  get refreshFailed(): boolean { return this.#refreshFailed; }
  get canSave(): boolean {
    return !this.bindings.pending && !this.bindings.uncertain && !this.busy && !this.runtimeLoading() && this.editors.every(({ editor }) => editor.valid) &&
      (this.configuration.changed || this.editors.some(({ editor }) => editor.changed));
  }

  open = (): (() => void) => {
    this.#requested = 'configuration';
    this.#session = new AbortController();
    this.#saving = false;
    this.#committed = false;
    this.#refreshFailed = false;
    if (this.bindings.open()) void this.inspect();
    else if (this.configuration.snapshot && !this.configuration.editingDisabled) this.#acceptSnapshot([]);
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
    if (!this.busy && this.canGoBack) this.#requested = this.steps[this.steps.indexOf(this.step) - 1].kind;
  };

  reloadConfiguration = async (): Promise<void> => {
    this.#requested = 'configuration';
    if (this.#saving || this.bindings.pending || this.bindings.uncertain) return;
    this.bindings.reset();
    const { signal } = this.#session;
    await this.configuration.load();
    if (!signal.aborted) this.#acceptSnapshot([]);
  };

  #acceptSnapshot(changed: readonly EditorStep[]): void {
    const snapshot = this.configuration.snapshot;
    if (!snapshot) return;
    for (const step of this.editors) step.editor.accept(snapshot, changed.includes(step));
  }

  refreshStatus = async (): Promise<void> => {
    if (this.#refreshing) return;
    this.#refreshing = true;
    try {
      this.#refreshFailed = !await this.refreshWorkspace();
    } catch {
      this.#refreshFailed = true;
    } finally {
      this.#refreshing = false;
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
      if (saved || !this.configuration.snapshot) {
        this.#committed = saved;
        this.#requested = 'configuration';
        await this.configuration.load(saved);
        if (signal.aborted) return;
        this.#acceptSnapshot([]);
        if (saved) await this.refreshStatus();
      }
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
    const input = this.configuration.validate();
    if (!input) {
      this.#requested = 'configuration';
      return;
    }
    const { signal } = this.#session;
    this.#saving = true;
    try {
      await this.#persist(input, signal);
    } finally {
      if (!signal.aborted) this.#saving = false;
    }
  };

  #recover(): void {
    if (this.configuration.status !== 'ready' || this.configuration.editingDisabled) {
      for (const { editor } of this.editors) editor.close();
    }
    this.#requested = 'configuration';
  }

  async #persist(input: PreparedConfiguration, signal: AbortSignal): Promise<void> {
    const targets = targetChanges(this.editors);
    if (!targets) return;
    if (this.bindings.competing()) {
      for (const { editor } of this.editors) editor.clearSecrets();
      return;
    }
    this.bindings.reset();
    this.#committed = false;
    const changes = freezeCommand({
      ...(this.configuration.changed ? { configuration: input.configuration } : {}),
      expected_revision: input.expected_revision, ...targets
    });
    const changed = this.editors.filter(({ editor }) => editor.changed);
    for (const { editor } of changed) editor.clearSecrets();
    if (Object.values(changes.http_targets).includes(null)) {
      this.configuration.beginReview();
      await this.bindings.prepare(changes, signal);
      return;
    }
    try {
      const saved = await this.configuration.save(changes);
      if (signal.aborted) return;
      if (saved) {
        this.#acceptSnapshot(changed);
      } else {
        this.#recover();
      }
    } finally {
      if (!signal.aborted) await this.refreshStatus();
    }
  }
}
