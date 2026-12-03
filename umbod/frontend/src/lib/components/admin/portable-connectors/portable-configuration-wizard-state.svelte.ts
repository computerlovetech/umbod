import type { PortableConfigurationState } from './portable-configuration-state.svelte.js';
import type { PortableHttpAuthenticationState } from './portable-http-authentication-state.svelte.js';

const configurationStep = { id: 'configuration', label: 'Configuration' } as const;
const authenticationStep = { id: 'authentication', label: 'HTTP authentication' } as const;
const summaryStep = { id: 'configuration', label: 'Setup summary' } as const;
type Step = typeof configurationStep | typeof authenticationStep | typeof summaryStep;

export class PortableConfigurationWizardState {
  #requested = $state<Step['id']>('configuration');
  #saving = $state(false);
  #refreshing = $state(false);
  #refreshFailed = $state(false);

  constructor(
    readonly configuration: PortableConfigurationState,
    readonly authentication: PortableHttpAuthenticationState | undefined,
    private readonly refreshWorkspace: () => Promise<boolean>,
    private readonly runtimeLoading: () => boolean
  ) {}

  get steps(): readonly Step[] {
    const hasAuthentication = Boolean(this.authentication?.targets.length || this.authentication?.notice);
    if (!hasAuthentication) return [this.configuration.fields.length ? configurationStep : summaryStep];
    return this.configuration.fields.length ? [configurationStep, authenticationStep] : [authenticationStep];
  }

  get step(): Step { return this.steps.find(({ id }) => id === this.#requested) ?? this.steps[0]; }
  get canGoBack(): boolean { return this.step !== this.steps[0]; }
  get hasNext(): boolean { return this.step !== this.steps.at(-1); }
  get saving(): boolean { return this.#saving; }
  get busy(): boolean { return this.#saving || this.#refreshing || this.configuration.savingDisabled || (this.authentication?.busy ?? false); }
  get refreshFailed(): boolean { return this.#refreshFailed; }
  get canSave(): boolean {
    const notice = this.authentication?.notice;
    return !this.busy && !this.runtimeLoading() && !this.authentication?.loading && (!notice || notice.kind === 'success') &&
      this.authentication?.valid !== false && (this.configuration.changed || this.authentication?.changed === true);
  }

  open = (): (() => void) => {
    this.#requested = 'configuration';
    this.#refreshFailed = false;
    this.configuration.initialize();
    const closeAuthentication = this.authentication?.open();
    return () => {
      this.configuration.resetCheck();
      closeAuthentication?.();
    };
  };

  back = (): void => {
    if (!this.busy) this.#requested = 'configuration';
  };

  reloadAuthentication = async (): Promise<void> => {
    if (!this.authentication || this.busy) return;
    await Promise.all([this.authentication.load(), this.refreshStatus()]);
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
    if (this.busy || this.configuration.status !== 'ready' || this.authentication?.loading) return;
    if (this.hasNext) {
      if (this.configuration.validate()) this.#requested = 'authentication';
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
        if (this.authentication?.changed) await this.authentication.save();
      } else {
        this.#requested = 'configuration';
      }
    } finally {
      await this.refreshStatus();
    }
  }

  async #saveConfiguration(): Promise<boolean> {
    if (!this.configuration.changed || await this.configuration.save()) return true;
    if (this.configuration.status === 'load-error') this.authentication?.clearDrafts();
    return false;
  }
}
