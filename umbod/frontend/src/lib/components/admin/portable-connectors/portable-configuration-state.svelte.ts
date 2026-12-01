import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { PortableConfigurationInput, PortableConnectorConfiguration, PortableConnectorField } from '#lib/admin/portable-connectors/domain/schemas.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { portableRow, type PortableConnectorRow } from '#lib/admin/unified-connectors.js';
import { portableAccessFailure, portableEligibilityMessage } from './portable-runtime-feedback.js';

type ConfigurationApi = Pick<PortableConnectors, 'getConfiguration' | 'replaceConfiguration' | 'checkConfiguration'>;
type CheckStatus = 'idle' | 'checking' | 'passed' | 'rejected' | 'failed';
type SaveStatus = 'idle' | 'saving' | 'saved' | 'save-error' | 'write-unconfirmed';
type ConfigurationState =
  | { status: 'loading' | 'load-error' }
  | { status: 'ready'; detail: PortableConnectorConfiguration; save: SaveStatus };

function fieldError(field: PortableConnectorField, value: string | undefined): string | undefined {
  if (value === undefined) return field.required ? `${field.label} is required.` : undefined;
  if (field.choices.length && !field.choices.includes(value)) return `Choose an option for ${field.label}.`;
  const length = [...value].length;
  if (length < field.min_length) return `${field.label} must have at least ${field.min_length} characters.`;
  if (length > field.max_length) return `${field.label} must have at most ${field.max_length} characters.`;
  return undefined;
}

function checkFailureMessage(error: unknown): string {
  const access = portableAccessFailure(error);
  if (access === 'expired') return 'Sign in again to check this configuration.';
  if (access === 'denied') return 'You do not have permission to check this configuration.';
  if (error instanceof HttpError && error.status === 422) return 'The configuration could not be checked. Review the values and try again.';
  return portableEligibilityMessage(error) ?? 'Configuration check is unavailable. Try again later.';
}

export class PortableConfigurationState {
  #connector: PortableConnectorRow;
  #configuration = $state.raw<ConfigurationState>({ status: 'loading' });
  #draft = $state.raw<Readonly<Record<string, string>>>({});
  #submitted = $state(false);
  #checkStatus = $state<CheckStatus>('idle');
  #checkFailure = $state('');
  #initialized = false;
  #request: AbortController | undefined;
  #checkRequest: AbortController | undefined;

  constructor(
    initial: PortableConnectorRow,
    private readonly api: ConfigurationApi,
    private readonly runtimeWriting: () => boolean = () => false,
    private readonly onSaveSettled: () => void = () => {},
    private readonly runtimeSupportsCheck: () => boolean = () => false,
    private readonly onSaveStart: () => void = () => {}
  ) {
    this.#connector = $state.raw(initial);
  }

  get status(): ConfigurationState['status'] { return this.#configuration.status; }

  get connector(): PortableConnectorRow {
    return this.#connector;
  }

  get saveStatus(): SaveStatus {
    return this.#configuration.status === 'ready' ? this.#configuration.save : 'idle';
  }

  get editingDisabled(): boolean { return this.saveStatus === 'saving' || this.saveStatus === 'write-unconfirmed'; }

  get checkStatus(): CheckStatus { return this.#checkStatus; }

  get checkFailure(): string { return this.#checkFailure; }

  get checkAvailable(): boolean { return this.runtimeSupportsCheck(); }

  get checkingDisabled(): boolean { return this.savingDisabled || !this.checkAvailable; }

  get savingDisabled(): boolean { return this.editingDisabled || this.runtimeWriting() || this.#checkStatus === 'checking'; }

  get fields(): readonly Readonly<PortableConnectorField>[] {
    return this.#configuration.status === 'ready' ? this.#configuration.detail.fields : [];
  }

  value(field: PortableConnectorField): string | undefined {
    if (Object.hasOwn(this.#draft, field.name)) return this.#draft[field.name];
    return field.required && !field.choices.length ? '' : undefined;
  }

  errorFor(field: PortableConnectorField): string | undefined {
    return this.#submitted ? fieldError(field, this.value(field)) : undefined;
  }

  change = (field: PortableConnectorField, value: string | undefined): void => {
    if (this.#configuration.status !== 'ready' || this.editingDisabled) return;
    const { [field.name]: _, ...remaining } = this.#draft;
    this.#draft = value === undefined ? remaining : { ...remaining, [field.name]: value };
    this.#configuration = { ...this.#configuration, save: 'idle' };
    if (!this.#checkRequest) this.#checkStatus = 'idle';
  };

  initialize = (): void => {
    if (this.#initialized) return;
    this.#initialized = true;
    void this.load();
  };

  load = async (): Promise<void> => {
    if (this.#request || this.#checkRequest) return;
    this.#checkStatus = 'idle';
    const request = new AbortController();
    this.#request = request;
    this.#configuration = { status: 'loading' };
    try {
      const detail = await this.api.getConfiguration(this.#connector.id, request.signal);
      if (!request.signal.aborted) this.#accept(detail, 'idle');
    } catch {
      if (!request.signal.aborted) this.#configuration = { status: 'load-error' };
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  };

  check = async (): Promise<void> => {
    if (this.status !== 'ready' || this.#request || this.checkingDisabled) return;
    const input = this.#validatedInput();
    if (!input) return;
    const draft = this.#draft;
    const request = new AbortController();
    this.#checkRequest = request;
    this.#checkStatus = 'checking';
    try {
      const result = await this.api.checkConfiguration(this.#connector.id, input, request.signal);
      if (!request.signal.aborted && draft === this.#draft) this.#checkStatus = result.valid ? 'passed' : 'rejected';
    } catch (error) {
      if (!request.signal.aborted && draft === this.#draft) {
        this.#checkFailure = checkFailureMessage(error);
        this.#checkStatus = 'failed';
      }
    } finally {
      if (this.#checkRequest === request) {
        this.#checkRequest = undefined;
        if (this.#checkStatus === 'checking') this.#checkStatus = 'idle';
      }
    }
  };

  resetCheck = (): void => {
    this.#checkRequest?.abort();
    this.#checkRequest = undefined;
    this.#checkStatus = 'idle';
  };

  save = async (): Promise<boolean> => {
    const current = this.#configuration;
    if (current.status !== 'ready' || this.#request || this.savingDisabled) return false;
    const input = this.#validatedInput();
    if (!input) return false;
    const request = new AbortController();
    this.#request = request;
    this.#configuration = { ...current, save: 'saving' };
    this.onSaveStart();
    try {
      const detail = await this.api.replaceConfiguration(this.#connector.id, input, request.signal);
      if (request.signal.aborted) return false;
      this.#accept(detail, 'saved');
      return true;
    } catch (error) {
      if (!request.signal.aborted) {
        if (portableAccessFailure(error)) {
          this.#draft = {};
          this.#configuration = { status: 'load-error' };
        } else {
          const rejected = error instanceof HttpError && error.status >= 400 && error.status < 500;
          this.#configuration = { ...current, save: rejected ? 'save-error' : 'write-unconfirmed' };
        }
      }
      return false;
    } finally {
      if (this.#request === request) {
        this.#request = undefined;
        this.onSaveSettled();
      }
    }
  };

  invalidate(): void {
    this.dispose();
    this.#initialized = false;
    this.#configuration = { status: 'loading' };
    this.#draft = {};
    this.#submitted = false;
  }

  updateConnector(connector: PortableConnectorRow): void {
    this.#connector = connector;
  }

  dispose = (): void => {
    this.resetCheck();
    this.#request?.abort();
    this.#request = undefined;
  };

  #validatedInput(): PortableConfigurationInput | undefined {
    this.#submitted = true;
    if (this.fields.some((field) => this.errorFor(field))) return undefined;
    const configuration = Object.fromEntries(this.fields.flatMap((field) => {
      const value = this.value(field);
      return value === undefined ? [] : [[field.name, value] as const];
    }));
    return { configuration };
  }

  #accept(detail: PortableConnectorConfiguration, save: 'idle' | 'saved'): void {
    this.updateConnector(portableRow(detail.connector));
    this.#draft = detail.configuration ?? {};
    this.#submitted = false;
    this.#configuration = { status: 'ready', detail, save };
  }
}
