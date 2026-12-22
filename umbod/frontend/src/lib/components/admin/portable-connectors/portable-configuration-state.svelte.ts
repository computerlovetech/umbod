import { ConfigurationDraft, type RuntimeField } from '#lib/components/domains/connectors/portable/configuration-draft.js';
import { checkUnavailableSchema } from '#lib/admin/configuration-contract.js';
import { configurationRejectedSchema, isConfigurationConflict } from '#lib/admin/portable-connectors/credential-failure.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { PortableConfigurationInput, PortableConnectorConfiguration, PortableConnectorField } from '#lib/admin/portable-connectors/domain/schemas.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { portableRow, type PortableConnectorRow } from '#lib/admin/unified-connectors.js';
import { portableAccessFailure, portableEligibilityMessage } from './portable-runtime-feedback.js';
import type { PortableConfigurationChanges } from '#lib/admin/portable-connectors/domain/schemas.js';

export type PreparedConfiguration = PortableConfigurationInput & { expected_revision: string };
type ConfigurationApi = PortableConnectors['configuration'];
type CheckState =
  | { status: 'idle' | 'checking' | 'passed' }
  | { status: 'rejected'; message: string | undefined; fieldMessages: Readonly<Record<string, string>> }
  | { status: 'failed'; message: string };
const rejectedConfiguration = 'The connector rejected this configuration.';
const rejectedFieldsFallback = `${rejectedConfiguration} Review the settings and try again.`;
const rejectedDefaultFallback = 'The connector rejected its default configuration. Contact the connector author.';
type SaveStatus = 'idle' | 'saving' | 'saved' | 'save-error' | 'stale' | 'write-unconfirmed';
type ConfigurationState =
  | { status: 'loading' | 'load-error' }
  | { status: 'ready'; detail: PortableConnectorConfiguration; save: SaveStatus };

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
  #draft = $state.raw(new ConfigurationDraft({}));
  #submitted = $state(false);
  #check = $state.raw<CheckState>({ status: 'idle' });
  #request: AbortController | undefined;
  #checkRequest: AbortController | undefined;

  constructor(
    initial: PortableConnectorRow,
    private readonly api: ConfigurationApi,
    private readonly runtimeWriting: () => boolean = () => false,
    readonly supportsCheck: () => boolean = () => false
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

  validate = (): PreparedConfiguration | undefined => {
    if (this.#configuration.status !== 'ready') return undefined;
    this.#submitted = true;
    const configuration = this.#draft.validate(this.fields);
    return configuration ? { configuration, expected_revision: this.#configuration.detail.revision } : undefined;
  };

  get editingDisabled(): boolean { return this.saveStatus === 'saving' || this.saveStatus === 'write-unconfirmed' || this.saveStatus === 'stale'; }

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

  reviewValue(name: string, value: string): string {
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
    this.#draft = this.#draft.change(field, value);
    this.#configuration = { ...this.#configuration, save: 'idle' };
    if (!this.#checkRequest) this.#check = { status: 'idle' };
  };

  get snapshot(): PortableConnectorConfiguration | undefined {
    return this.#configuration.status === 'ready' ? this.#configuration.detail : undefined;
  }

  load = async (saved = false): Promise<void> => {
    if (this.#request || this.#checkRequest) return;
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
    this.#check = { status: 'idle' };
    if (this.#configuration.status === 'ready') this.#configuration = { ...this.#configuration, save: 'idle' };
  }

  save = async (changes: PortableConfigurationChanges): Promise<boolean> => {
    const current = this.#configuration;
    if (current.status !== 'ready' || this.#request || this.savingDisabled) return false;
    const request = new AbortController();
    this.#request = request;
    this.#check = { status: 'idle' };
    this.#configuration = { ...current, save: 'saving' };
    try {
      const detail = await this.api.replace(this.#connector.id, changes, request.signal);
      if (request.signal.aborted) return false;
      if (detail.http_authentication.active_revision_id !== changes.expected_active_revision_id) {
        this.#configuration = { ...current, save: 'stale' };
        return false;
      }
      this.#accept(detail, 'saved');
      return true;
    } catch (error) {
      if (!request.signal.aborted) {
        if (portableAccessFailure(error)) {
          this.#draft = new ConfigurationDraft({});
          this.#configuration = { status: 'load-error' };
        } else {
          const failure = this.#saveFailure(error);
          this.#configuration = { ...current, save: failure };
        }
      }
      return false;
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  };

  #saveFailure(error: unknown): SaveStatus {
    if (!(error instanceof HttpError)) return 'write-unconfirmed';
    if (error.status === 422 && configurationRejectedSchema.safeParse(error.body).success) {
      this.#check = { status: 'rejected', message: undefined, fieldMessages: {} };
      return 'idle';
    }
    const eligibility = portableEligibilityMessage(error);
    if (eligibility || (error.status === 503 && checkUnavailableSchema.safeParse(error.body).success)) {
      this.#check = { status: 'failed', message: eligibility ?? 'Configuration check is unavailable. Try again later.' };
      return 'idle';
    }
    const rejected = error.status >= 400 && error.status < 500;
    if (error.status === 409) return 'stale';
    return rejected ? 'save-error' : 'write-unconfirmed';
  }

  invalidate(): void {
    this.dispose();
    this.#configuration = { status: 'loading' };
    this.#draft = new ConfigurationDraft({});
    this.#submitted = false;
  }

  updateConnector(connector: PortableConnectorRow): void {
    this.#connector = connector;
  }

  dispose = (): void => {
    this.#checkRequest?.abort();
    this.#checkRequest = undefined;
    this.#check = { status: 'idle' };
    this.#request?.abort();
    this.#request = undefined;
  };

  #accept(detail: PortableConnectorConfiguration, save: 'idle' | 'saved'): void {
    this.updateConnector(portableRow(detail.connector));
    this.#draft = new ConfigurationDraft(detail.configuration ?? {});
    this.#submitted = false;
    this.#configuration = { status: 'ready', detail, save };
  }
}
