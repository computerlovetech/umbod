import { ConfigurationDraft, type RuntimeField } from '#lib/components/domains/connectors/sdk/configuration-draft.js';
import { bindingUnavailableSchema, configurationRejectedSchema, fieldRejectionSchema, isConfigurationConflict } from '#lib/admin/sdk-connectors/credential-failure.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { SdkConfigurationInput, SdkConnectorConfiguration, SdkConnectorField, SettingValue, ConnectionTestResult } from '#lib/admin/sdk-connectors/domain/schemas.js';
import type { SdkConnectors } from '#lib/admin/sdk-connectors/port.js';
import type { SdkConnectorRow } from '#lib/admin/unified-connectors.js';
import { sdkAccessFailure, sdkEligibilityMessage } from './sdk-runtime-feedback.js';

export type PreparedConfiguration = SdkConfigurationInput & { expected_revision: string };
type ConfigurationApi = SdkConnectors['configuration'];
type ProbeStatus = 'idle' | 'testing' | 'unavailable' | ConnectionTestResult['status'];
type CheckState =
  | { status: 'idle' | 'checking' | 'passed' }
  | { status: 'rejected'; message: string | undefined; fieldMessages: Readonly<Record<string, string>> }
  | { status: 'failed'; message: string };
const rejectedConfiguration = 'The connector rejected this configuration.';
const rejectedFieldsFallback = `${rejectedConfiguration} Review the settings and try again.`;
const rejectedDefaultFallback = 'The connector rejected its default configuration. Contact the connector author.';
type SaveStatus = 'idle' | 'saved' | 'save-error' | 'stale';
type ConfigurationState =
  | { status: 'loading' | 'load-error' }
  | { status: 'ready'; detail: SdkConnectorConfiguration; save: SaveStatus };

function checkFailureMessage(error: unknown): string {
  const access = sdkAccessFailure(error);
  if (access === 'expired') return 'Sign in again to check this configuration.';
  if (access === 'denied') return 'You do not have permission to check this configuration.';
  if (error instanceof HttpError && error.status === 422) return 'The configuration could not be checked. Review the values and try again.';
  return sdkEligibilityMessage(error) ?? 'Configuration check is unavailable. Try again later.';
}

export class SdkConfigurationState {
  #connector: SdkConnectorRow;
  #configuration = $state.raw<ConfigurationState>({ status: 'loading' });
  #draft = $state.raw(new ConfigurationDraft({}));
  #submitted = $state(false);
  #edited = $state(false);
  #check = $state.raw<CheckState>({ status: 'idle' });
  #request: AbortController | undefined;
  #checkRequest: AbortController | undefined;
  #probeRequest: AbortController | undefined;
  #probe = $state<ProbeStatus>('idle');

  constructor(
    initial: SdkConnectorRow,
    private readonly api: ConfigurationApi,
    private readonly runtimeWriting: () => boolean = () => false,
    readonly supportsCheck: () => boolean = () => false
  ) {
    this.#connector = $state.raw(initial);
  }

  get status(): ConfigurationState['status'] { return this.#configuration.status; }

  get connector(): SdkConnectorRow {
    return this.#connector;
  }

  get saveStatus(): SaveStatus {
    return this.#configuration.status === 'ready' ? this.#configuration.save : 'idle';
  }

  get edited(): boolean { return this.#edited && this.changed; }

  get changed(): boolean {
    if (this.#configuration.status !== 'ready') return false;
    const saved = this.#configuration.detail.configuration;
    return saved === null || this.fields.some((field) => {
      const value = Object.hasOwn(saved, field.name) ? String(saved[field.name]) : undefined;
      return value !== this.value(field);
    });
  }

  validate = (): PreparedConfiguration | undefined => {
    if (this.#configuration.status !== 'ready') return undefined;
    this.#submitted = true;
    const configuration = this.#draft.validate(this.fields);
    return configuration ? { configuration, expected_revision: this.#configuration.detail.revision } : undefined;
  };

  get editingDisabled(): boolean { return this.saveStatus === 'stale'; }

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

  get savingDisabled(): boolean { return this.editingDisabled || this.runtimeWriting() || this.checkStatus === 'checking' || this.#probe === 'testing'; }

  get fields(): readonly Readonly<SdkConnectorField>[] {
    return this.#configuration.status === 'ready' ? this.#configuration.detail.fields : [];
  }

  reviewValue(name: string, value: SettingValue): string {
    const field = this.snapshot?.fields.find((candidate) => candidate.name === name);
    if (field?.writeOnly !== false || /secret|password|credential|token|client[ _-]?id|api[ _-]?key|private[ _-]?key/i.test(name)) return '••••';
    return JSON.stringify(value);
  }

  value(field: RuntimeField): string | undefined {
    return this.#draft.value(field);
  }

  errorFor(field: RuntimeField): string | undefined {
    const schemaError = this.#submitted ? this.#draft.errorFor(field) : undefined;
    if (schemaError) return schemaError;
    const check = this.#check;
    return check.status === 'rejected' && Object.hasOwn(check.fieldMessages, field.name)
      ? check.fieldMessages[field.name] : undefined;
  }

  change = (field: RuntimeField, value: string | undefined): void => {
    if (this.#configuration.status !== 'ready' || this.editingDisabled) return;
    this.#resetProbe();
    this.#draft = this.#draft.change(field, value);
    this.#edited = true;
    this.#configuration = { ...this.#configuration, save: 'idle' };
    if (!this.#checkRequest) this.#check = { status: 'idle' };
  };

  get snapshot(): SdkConnectorConfiguration | undefined {
    return this.#configuration.status === 'ready' ? this.#configuration.detail : undefined;
  }

  load = async (saved = false): Promise<void> => {
    if (this.#request || this.#checkRequest) return;
    this.#resetProbe();
    this.#check = { status: 'idle' };
    const request = new AbortController();
    this.#request = request;
    this.#configuration = { status: 'loading' };
    try {
      const detail = await this.api.get(this.#connector.id, request.signal);
      if (!request.signal.aborted) this.#accept(detail, saved ? 'saved' : 'idle');
    } catch {
      if (!request.signal.aborted) this.#configuration = { status: 'load-error' };
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  };

  get probeStatus(): ProbeStatus { return this.#probe; }

  testConnection = async (): Promise<void> => {
    const snapshot = this.snapshot;
    if (!snapshot?.connection_test || this.changed || this.savingDisabled) return;
    const request = new AbortController();
    this.#probeRequest = request;
    this.#probe = 'testing';
    try {
      const result = await this.api.testConnection(this.#connector.id, snapshot.revision, request.signal);
      if (!request.signal.aborted && snapshot === this.snapshot) this.#probe = result.status;
    } catch (error) {
      if (request.signal.aborted || snapshot !== this.snapshot) return;
      if (error instanceof HttpError && error.status === 409) this.markStale();
      else this.#probe = 'unavailable';
    } finally {
      if (this.#probeRequest === request) {
        this.#probeRequest = undefined;
        if (this.#probe === 'testing') this.#probe = 'idle';
      }
    }
  };

  #resetProbe(): void {
    this.#probeRequest?.abort();
    this.#probeRequest = undefined;
    this.#probe = 'idle';
  }

  check = async (): Promise<boolean> => {
    if (this.status !== 'ready' || this.#request || this.savingDisabled) return false;
    if (!this.supportsCheck()) return false;
    const input = this.validate();
    if (!input) return false;
    const draft = this.#draft;
    const request = new AbortController();
    this.#checkRequest = request;
    this.#check = { status: 'checking' };
    try {
      const result = await this.api.validate(this.#connector.id, input, request.signal);
      if (request.signal.aborted || draft !== this.#draft) return false;
      if (result.valid) {
        this.#check = { status: 'passed' };
      } else {
        const messages = result.field_messages;
        const fieldMessages = Object.fromEntries(this.fields.flatMap(({ name }) =>
          messages && Object.hasOwn(messages, name) && messages[name] ? [[name, messages[name]] as const] : []
        ));
        this.#check = { status: 'rejected', message: result.message, fieldMessages };
      }
      return result.valid;
    } catch (error) {
      if (!request.signal.aborted && draft === this.#draft) {
        if (isConfigurationConflict(error) && this.#configuration.status === 'ready') {
          this.#configuration = { ...this.#configuration, save: 'stale' };
        } else {
          this.#check = { status: 'failed', message: checkFailureMessage(error) };
        }
      }
      return false;
    } finally {
      if (this.#checkRequest === request) {
        this.#checkRequest = undefined;
        if (this.checkStatus === 'checking') this.#check = { status: 'idle' };
      }
    }
  };

  beginReview(): void {
    this.#resetProbe();
    this.#check = { status: 'idle' };
    if (this.#configuration.status === 'ready') this.#configuration = { ...this.#configuration, save: 'idle' };
  }

  publicationChanged(): void {
    if (!this.edited) this.invalidate();
    else this.markStale();
  }

  markStale(): void {
    this.#resetProbe();
    if (this.#configuration.status === 'ready') this.#configuration = { ...this.#configuration, save: 'stale' };
  }

  reject(error: unknown): void {
    if (this.#configuration.status !== 'ready') return;
    if (sdkAccessFailure(error)) {
      this.#draft = new ConfigurationDraft({});
      this.#configuration = { status: 'load-error' };
      return;
    }
    this.#configuration = { ...this.#configuration, save: this.#saveFailure(error) };
  }

  #saveFailure(error: unknown): SaveStatus {
    if (!(error instanceof HttpError)) return 'save-error';
    const field = fieldRejectionSchema.safeParse(error.body).data?.detail.field;
    if (error.status === 422 && field && this.fields.some(({ name }) => name === field)) {
      this.#check = { status: 'rejected', message: undefined, fieldMessages: { [field]: 'The connector rejected this value. Check the setting and try again.' } };
      return 'idle';
    }
    if (error.status === 422 && configurationRejectedSchema.safeParse(error.body).success) {
      this.#check = { status: 'rejected', message: undefined, fieldMessages: {} };
      return 'idle';
    }
    const eligibility = sdkEligibilityMessage(error);
    if (eligibility || (error.status === 503 && bindingUnavailableSchema.safeParse(error.body).success)) {
      this.#check = { status: 'failed', message: eligibility ?? 'Configuration check is unavailable. Try again later.' };
      return 'idle';
    }
    return error.status === 409 ? 'stale' : 'save-error';
  }

  invalidate(): void {
    this.dispose();
    this.#configuration = { status: 'loading' };
    this.#draft = new ConfigurationDraft({});
    this.#submitted = false;
  }

  updateConnector(connector: SdkConnectorRow): void {
    this.#connector = connector;
  }

  dispose = (): void => {
    this.#resetProbe();
    this.#checkRequest?.abort();
    this.#checkRequest = undefined;
    this.#check = { status: 'idle' };
    this.#request?.abort();
    this.#request = undefined;
  };

  #accept(detail: SdkConnectorConfiguration, save: 'idle' | 'saved'): void {
    this.#draft = new ConfigurationDraft(detail.configuration ?? {});
    this.#edited = false;
    this.#submitted = false;
    this.#configuration = { status: 'ready', detail, save };
  }
}
