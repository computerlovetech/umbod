import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { PortableConfigurationInput, PortableConnectorConfiguration, PortableConnectorField } from '#lib/admin/portable-connectors/domain/schemas.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { portableRow, type PortableConnectorRow } from '#lib/admin/unified-connectors.js';
import { portableAccessFailure, portableEligibilityMessage } from './portable-runtime-feedback.js';

type ConfigurationApi = Pick<PortableConnectors, 'getConfiguration' | 'replaceConfiguration' | 'checkConfiguration'>;
type CheckState =
  | { status: 'idle' | 'checking' }
  | { status: 'rejected'; message: string | undefined; fieldMessages: Readonly<Record<string, string>> }
  | { status: 'failed'; message: string };
const rejectedConfiguration = 'The connector rejected this configuration.';
const rejectedFieldsFallback = `${rejectedConfiguration} Review the settings and try again.`;
const rejectedDefaultFallback = 'The connector rejected its default configuration. Contact the connector author.';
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
  #check = $state.raw<CheckState>({ status: 'idle' });
  #initialized = false;
  #request: AbortController | undefined;
  #checkRequest: AbortController | undefined;

  constructor(
    initial: PortableConnectorRow,
    private readonly api: ConfigurationApi,
    private readonly runtimeWriting: () => boolean = () => false,
    private readonly runtimeRequiresCheck: () => boolean = () => false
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

  get changed(): boolean {
    if (this.#configuration.status !== 'ready') return false;
    const saved = this.#configuration.detail.configuration;
    return saved === null || this.fields.some((field) => (saved?.[field.name] ?? undefined) !== this.value(field));
  }

  validate = (): boolean => this.#validatedInput() !== undefined;

  get editingDisabled(): boolean { return this.saveStatus === 'saving' || this.saveStatus === 'write-unconfirmed'; }

  get checkStatus(): CheckState['status'] { return this.#check.status; }

  get checkFeedback(): string | undefined {
    const check = this.#check;
    if (check.status === 'failed') return check.message;
    if (check.status !== 'rejected') return undefined;
    const { message, fieldMessages } = check;
    if (!this.fields.length) {
      if (!message || message === rejectedConfiguration || message === rejectedDefaultFallback) return rejectedDefaultFallback;
      return `${message} Contact the connector author.`;
    }
    const fieldErrors = Object.values(fieldMessages);
    if (!fieldErrors.length) return message || rejectedFieldsFallback;
    if (!message || message === rejectedConfiguration || message === rejectedFieldsFallback || fieldErrors.includes(message)) return undefined;
    return message;
  }

  get savingDisabled(): boolean { return this.editingDisabled || this.runtimeWriting() || this.checkStatus === 'checking'; }

  get fields(): readonly Readonly<PortableConnectorField>[] {
    return this.#configuration.status === 'ready' ? this.#configuration.detail.fields : [];
  }

  value(field: PortableConnectorField): string | undefined {
    if (Object.hasOwn(this.#draft, field.name)) return this.#draft[field.name];
    return field.required && !field.choices.length ? '' : undefined;
  }

  errorFor(field: PortableConnectorField): string | undefined {
    const schemaError = this.#submitted ? fieldError(field, this.value(field)) : undefined;
    if (schemaError) return schemaError;
    const check = this.#check;
    return check.status === 'rejected' && Object.hasOwn(check.fieldMessages, field.name)
      ? check.fieldMessages[field.name] : undefined;
  }

  change = (field: PortableConnectorField, value: string | undefined): void => {
    if (this.#configuration.status !== 'ready' || this.editingDisabled) return;
    const draft = { ...this.#draft };
    delete draft[field.name];
    this.#draft = value === undefined ? draft : { ...draft, [field.name]: value };
    this.#configuration = { ...this.#configuration, save: 'idle' };
    if (!this.#checkRequest) this.#check = { status: 'idle' };
  };

  initialize = (): void => {
    if (this.#initialized) return;
    this.#initialized = true;
    void this.load();
  };

  load = async (): Promise<void> => {
    if (this.#request || this.#checkRequest) return;
    this.#check = { status: 'idle' };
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

  check = async (): Promise<boolean> => {
    if (this.status !== 'ready' || this.#request || this.savingDisabled) return false;
    if (!this.runtimeRequiresCheck()) return true;
    const input = this.#validatedInput();
    if (!input) return false;
    const draft = this.#draft;
    const request = new AbortController();
    this.#checkRequest = request;
    this.#check = { status: 'checking' };
    try {
      const result = await this.api.checkConfiguration(this.#connector.id, input, request.signal);
      if (request.signal.aborted || draft !== this.#draft) return false;
      if (!result.valid) {
        const messages = result.field_messages;
        const fieldMessages = Object.fromEntries(this.fields.flatMap(({ name }) =>
          messages && Object.hasOwn(messages, name) && messages[name] ? [[name, messages[name]] as const] : []
        ));
        this.#check = { status: 'rejected', message: result.message, fieldMessages };
      }
      return result.valid;
    } catch (error) {
      if (!request.signal.aborted && draft === this.#draft) {
        this.#check = { status: 'failed', message: checkFailureMessage(error) };
      }
      return false;
    } finally {
      if (this.#checkRequest === request) {
        this.#checkRequest = undefined;
        if (this.checkStatus === 'checking') this.#check = { status: 'idle' };
      }
    }
  };

  resetCheck = (): void => {
    this.#checkRequest?.abort();
    this.#checkRequest = undefined;
    this.#check = { status: 'idle' };
  };

  save = async (): Promise<boolean> => {
    const current = this.#configuration;
    if (current.status !== 'ready' || this.#request || this.savingDisabled) return false;
    const input = this.#validatedInput();
    if (!input) return false;
    const request = new AbortController();
    this.#request = request;
    this.#configuration = { ...current, save: 'saving' };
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
      if (this.#request === request) this.#request = undefined;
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
    if (this.fields.some((field) => fieldError(field, this.value(field)))) return undefined;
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
