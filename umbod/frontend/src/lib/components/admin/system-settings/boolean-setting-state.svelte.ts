import { AuthenticationRequiredError, HttpError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';
import type { BooleanSettingAdministration } from '#lib/admin/system-settings/boolean-setting-port.js';
import { revisionConflict, type BooleanSetting, type SettingDraft } from '#lib/admin/system-settings/domain/boolean-setting.js';

type Operation = 'read' | 'write';
type Failure = Readonly<{ kind: Operation | 'access' | 'unavailable' | 'conflict'; message: string }>;
type Messages = Record<Operation | 'conflict', string> & { unavailable?: string; access?: string };

export class BooleanSettingState {
  #saved = $state.raw<BooleanSetting | null>(null);
  #draft = $state.raw<SettingDraft | null>(null);
  #failure = $state.raw<Failure | null>(null);
  #pending = $state.raw<AbortController | null>(null);

  constructor(private readonly settings: BooleanSettingAdministration, private readonly messages: Messages) {}

  get saved(): BooleanSetting | null { return this.#saved; }
  get ready(): boolean { return this.#saved !== null; }
  get busy(): boolean { return this.#pending !== null; }
  get saving(): boolean { return this.busy && this.dirty; }
  get loading(): boolean { return !this.ready && this.#failure === null; }
  get dirty(): boolean { return this.#draft !== null; }
  get resetting(): boolean { return this.#draft?.operation === 'reset'; }
  get checked(): boolean { return this.#draft?.operation === 'set' ? this.#draft.value : (this.#saved?.value ?? false); }
  get canSet(): boolean { return !!this.#saved?.canSet && !this.resetting && !this.busy; }
  get canReset(): boolean { return !!this.#saved?.canReset && this.#saved.source === 'admin_override' && !this.resetting; }
  get allowed(): boolean { return this.#failure?.kind !== 'access'; }
  get conflicted(): boolean { return this.#failure?.kind === 'conflict'; }
  get canRetry(): boolean { return this.#failure?.kind === 'read' || this.conflicted; }
  get failure(): string | undefined { return this.#failure?.message; }

  load = async (): Promise<void> => {
    if (this.busy || this.ready || (this.#failure && !this.canRetry)) return;
    await this.#request('read', (signal) => this.settings.get(signal));
  };

  change = (value: boolean): void => {
    const saved = this.#saved;
    if (!this.canSet || !saved) return;
    if (value === saved.value) return this.discard();
    this.#draft = { revision: saved.revision, operation: 'set', value };
  };

  reset = (): void => {
    if (this.busy || !this.canReset || !this.#saved) return;
    this.#draft = { revision: this.#saved.revision, operation: 'reset' };
  };

  discard = (): void => {
    if (this.busy || !this.ready) return;
    this.#draft = null;
    if (this.#failure?.kind !== 'write') return;
    this.#saved = null;
    this.#failure = null;
    void this.load();
  };

  save = async (): Promise<void> => {
    const draft = this.#draft;
    if (this.busy || !draft) return;
    await this.#request('write', (signal) => this.settings.update(draft, signal));
  };

  dispose = (): void => {
    this.#pending?.abort();
    this.#pending = null;
  };

  async #request(operation: Operation, send: (signal: AbortSignal) => Promise<BooleanSetting>): Promise<void> {
    const controller = new AbortController();
    this.#pending = controller;
    this.#failure = null;
    try {
      const saved = await send(controller.signal);
      if (controller.signal.aborted) return;
      this.#saved = saved;
      this.#draft = null;
    } catch (error) {
      if (controller.signal.aborted) return;
      this.#failure = this.#classify(error, operation);
      if (this.#failure.kind !== 'write') {
        this.#saved = null;
        this.#draft = null;
      }
    } finally {
      if (!controller.signal.aborted) this.#pending = null;
    }
  }

  #classify(error: unknown, operation: Operation): Failure {
    if (error instanceof AuthenticationRequiredError || (error instanceof HttpError && error.status === 403)) {
      const message = error instanceof AuthenticationRequiredError
        ? 'Sign in again to access system settings.'
        : 'You do not have permission to access system settings.';
      return { kind: 'access', message: this.messages.access ?? message };
    }
    if (error instanceof SchemaValidationError && error.direction === 'inbound') {
      return { kind: 'read', message: this.messages.read };
    }
    if (error instanceof HttpError && error.status === 409) {
      if (revisionConflict.safeParse(error.body).success) return { kind: 'conflict', message: this.messages.conflict };
      if (this.messages.unavailable) return { kind: 'unavailable', message: this.messages.unavailable };
    }
    return { kind: operation, message: this.messages[operation] };
  }
}
