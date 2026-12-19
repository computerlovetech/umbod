import type { PortableConfigurationState } from './portable-configuration-state.svelte.js';
import type { EditorStep } from './target-editors.js';

const configurationStep = { kind: 'configuration', label: 'Configuration' } as const;
const summaryStep = { kind: 'configuration', label: 'Setup summary' } as const;
type Step = typeof configurationStep | EditorStep | typeof summaryStep;

export class PortableConfigurationWizardState {
  #requested = $state<Step['kind']>('configuration');
  #saving = $state(false);
  #refreshing = $state(false);
  #refreshFailed = $state(false);

  constructor(
    readonly configuration: PortableConfigurationState,
    readonly editors: readonly EditorStep[],
    private readonly refreshWorkspace: () => Promise<boolean>,
    private readonly runtimeLoading: () => boolean
  ) {}

  get steps(): readonly Step[] {
    const visible = this.editors.filter(({ editor }) => editor.visible);
    if (this.configuration.fields.length) return [configurationStep, ...visible];
    return visible.length ? visible : [summaryStep];
  }

  get loading(): EditorStep | undefined { return this.editors.find(({ editor }) => editor.loading); }
  get failed(): EditorStep | undefined { return this.editors.find(({ editor }) => editor.discoveryFailed); }
  get current(): EditorStep | undefined { return this.editors.find(({ kind }) => kind === this.step.kind); }

  get step(): Step { return this.steps.find(({ kind }) => kind === this.#requested) ?? this.steps[0]; }
  get canGoBack(): boolean { return this.step !== this.steps[0]; }
  get hasNext(): boolean { return this.step !== this.steps.at(-1); }
  get saving(): boolean { return this.#saving; }
  get busy(): boolean { return this.#saving || this.#refreshing || this.configuration.savingDisabled || this.editors.some(({ editor }) => editor.busy); }
  get refreshFailed(): boolean { return this.#refreshFailed; }
  get canSave(): boolean {
    return !this.busy && !this.runtimeLoading() && !this.loading && this.editors.every(({ editor }) => editor.valid) &&
      (this.configuration.changed || this.editors.some(({ editor }) => editor.changed));
  }

  open = (): (() => void) => {
    this.#requested = 'configuration';
    this.#refreshFailed = false;
    this.configuration.initialize();
    const cleanup = this.editors.map(({ editor }) => editor.open());
    return () => {
      this.configuration.resetCheck();
      for (const close of cleanup) close();
    };
  };

  back = (): void => {
    if (!this.busy && this.canGoBack) this.#requested = this.steps[this.steps.indexOf(this.step) - 1].kind;
  };

  reload = async (step: EditorStep): Promise<void> => {
    if (this.busy || !this.editors.includes(step)) return;
    await Promise.all([step.editor.load(), this.refreshStatus()]);
  };

  revisionChanged = (): void => {
    this.#requested = 'configuration';
    this.configuration.invalidate();
    this.configuration.initialize();
  };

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

  advance = async (): Promise<void> => {
    if (this.busy || this.configuration.status !== 'ready' || this.loading) return;
    if (this.hasNext) {
      if (this.configuration.validate() && (!this.current || this.current.editor.valid)) {
        this.#requested = this.steps[this.steps.indexOf(this.step) + 1].kind;
      }
      return;
    }
    if (!this.canSave) return;
    if (!this.configuration.validate()) {
      this.#requested = 'configuration';
      return;
    }
    this.#saving = true;
    try {
      if (!await this.configuration.check()) {
        this.#requested = 'configuration';
        return;
      }
      await this.#persist();
    } finally {
      this.#saving = false;
    }
  };

  async #persist(): Promise<void> {
    try {
      if (await this.#saveConfiguration()) {
        for (const { kind, editor } of this.editors) {
          if (editor.changed && !await editor.save()) {
            this.#requested = kind;
            for (const other of this.editors) if (other.editor !== editor) other.editor.clearDrafts();
            break;
          }
        }
      } else {
        this.#requested = 'configuration';
      }
    } finally {
      await this.refreshStatus();
    }
  }

  async #saveConfiguration(): Promise<boolean> {
    if (!this.configuration.changed || await this.configuration.save()) return true;
    if (this.configuration.status === 'load-error') {
      for (const { editor } of this.editors) editor.clearDrafts();
    }
    return false;
  }
}
