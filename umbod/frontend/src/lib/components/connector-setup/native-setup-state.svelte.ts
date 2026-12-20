import type { NativeField, NativePending } from '#lib/admin/native-setup/domain.js';
import type { NativeResult, NativeSetup } from '#lib/admin/native-setup/port.js';
import type { PortableSetupStatus } from '#lib/components/domains/connectors/portable/portable-setup-presentation.js';

function validationError(field: NativeField, value: string, saved: boolean): string {
  if (!value || (field.secret && !value.trim())) return field.required && !(field.secret && saved) ? 'Enter a value.' : '';
  switch (field.type) {
    case 'integer': return /^[+-]?\d+$/.test(value) ? '' : 'Enter a whole number.';
    case 'number': return /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(value) && Number.isFinite(Number(value)) ? '' : 'Enter a number.';
    case 'boolean': return ['true', 'false'].includes(value) ? '' : 'Choose true or false.';
    case 'string': return '';
  }
}

export class NativeSetupState {
  #review = $state.raw<NativePending>();
  #status = $state.raw<PortableSetupStatus | undefined>({ kind: 'loading' });
  #draft = $state.raw<Record<string, string>>({});
  #ordered = $derived(this.#review?.fields.toSorted((a, b) => Number(a.secret) - Number(b.secret)) ?? []);
  #submitted = $state(false);
  #fresh = $state(false);
  #notice = $state('');
  #operation: AbortController | undefined;
  #deadline: ReturnType<typeof setTimeout> | undefined;

  constructor(
    private readonly id: string | undefined,
    private readonly api: NativeSetup,
    private readonly openConnector: (id: string) => void
  ) {}

  get status(): PortableSetupStatus | undefined { return this.#status; }
  get connector(): string | undefined { return this.#review?.connector_name; }
  get connectorId(): string | undefined { return this.#review?.connector_id; }
  get fields(): readonly NativeField[] { return this.#ordered; }
  get notice(): string { return this.#notice; }
  get retainSecrets(): boolean { return Boolean(this.#review?.configuration_saved && !this.#fresh); }

  value(field: NativeField): string {
    return Object.hasOwn(this.#draft, field.name) ? this.#draft[field.name] : '';
  }

  error(field: NativeField): string {
    return this.#submitted ? validationError(field, this.value(field), this.retainSecrets) : '';
  }

  change = (field: NativeField, value: string): void => {
    if (!this.#review || this.#status) return;
    if (this.value(field) === value) return;
    if (!field.secret) {
      this.#clearSecrets();
      this.#fresh = false;
    }
    this.#draft = { ...this.#draft, [field.name]: value };
    this.#notice = '';
  };

  #clearSecrets(): void {
    const draft = { ...this.#draft };
    for (const field of this.fields) {
      if (field.secret) delete draft[field.name];
    }
    this.#draft = draft;
  }

  close = (): void => {
    this.#operation?.abort();
    this.#operation = undefined;
    clearTimeout(this.#deadline);
    this.#status = { kind: 'loading' };
    this.#review = undefined;
    this.#draft = {};
    this.#submitted = false;
    this.#fresh = false;
    this.#notice = '';
  };

  open = (): void => {
    if (!this.id) {
      this.#status = { kind: 'unavailable' };
      return;
    }
    const id = this.id;
    void this.#run('loading', (signal) => this.api.get(id, signal));
  };

  checkStatus = (): void => {
    const id = this.id;
    if (id) void this.#run('checking', (signal) => this.api.get(id, signal));
  };

  approve = (): void => {
    const id = this.id;
    if (!id || !this.#actionable()) return;
    this.#submitted = true;
    if (this.fields.some((field) => this.error(field))) return;
    const settings = { ...this.#draft };
    for (const field of this.fields) {
      if (field.secret && !this.value(field).trim()) delete settings[field.name];
    }
    this.#clearSecrets();
    void this.#run('saving', (signal) => this.api.approve(id, { settings }, signal));
  };

  cancel = (): void => {
    const id = this.id;
    if (!id || !this.#actionable()) return;
    this.#draft = {};
    void this.#run('cancelling', (signal) => this.api.cancel(id, signal));
  };

  #actionable(): boolean {
    if (!this.#review || this.#status) return false;
    if (Date.parse(this.#review.expires_at) > Date.now()) return true;
    this.checkStatus();
    return false;
  }

  async #run(kind: 'loading' | 'checking' | 'saving' | 'cancelling', request: (signal: AbortSignal) => Promise<NativeResult>): Promise<void> {
    if (this.#operation) return;
    clearTimeout(this.#deadline);
    const operation = new AbortController();
    this.#operation = operation;
    if (kind === 'checking') this.#draft = {};
    this.#status = { kind };
    const result = await request(AbortSignal.any([operation.signal, AbortSignal.timeout(15_000)]));
    if (this.#operation !== operation) return;
    this.#operation = undefined;
    if (kind === 'saving' && this.#review && result.kind === 'check_unavailable') {
      this.#notice = 'Settings were not saved. Try again later and re-enter any replacement credentials.';
      this.#present(this.#review);
      return;
    }
    if (kind === 'saving' && this.#review && (result.kind === 'invalid' || result.kind === 'fresh_credentials_required')) {
      this.#fresh = result.kind === 'fresh_credentials_required';
      this.#notice = this.#fresh
        ? 'Re-enter credentials to use the changed settings, or restore the saved settings.'
        : 'Settings were not saved. Check the values and enter any new credentials again.';
      this.#present(this.#review);
      return;
    }
    this.close();
    if (result.kind === 'unknown' && (kind === 'saving' || kind === 'cancelling')) {
      this.checkStatus();
      return;
    }
    this.#accept(result);
  }

  #accept(result: NativeResult): void {
    if (result.kind !== 'review') {
      this.#status = { kind: result.kind === 'unavailable' ? 'unavailable' : 'retry' };
      return;
    }
    const review = result.review;
    switch (review.status) {
      case 'ready':
        this.#status = { kind: 'opening' };
        this.openConnector(review.connector_id);
        break;
      case 'needs_attention':
        this.#status = { kind: 'needs_attention', reason: review.reason };
        break;
      case 'waiting_for_user':
        this.#draft = review.settings;
        this.#present(review);
        break;
    }
  }

  #present(review: NativePending): void {
    const remaining = Date.parse(review.expires_at) - Date.now();
    if (remaining <= 0) {
      this.close();
      this.#status = { kind: 'needs_attention', reason: 'expired' };
      return;
    }
    this.#review = review;
    this.#status = undefined;
    this.#deadline = setTimeout(this.checkStatus, Math.min(remaining, 2_147_483_647));
  }
}
