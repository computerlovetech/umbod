import {
  bearerTokenSchema, httpAuthenticationTypeSchema, httpsOriginSchema, type HttpAuthenticationType
} from '#lib/admin/portable-connectors/domain/http-authentication.js';
import {
  httpSetupApprovalSchema, type HttpSetupApprovalField, type HttpSetupReview
} from '#lib/admin/portable-connectors/domain/http-setup.js';
import type { HttpSetup, HttpSetupResult } from '#lib/admin/portable-connectors/http-setup-port.js';
import type { HttpSetupProposal, HttpSetupStatus } from '#lib/components/shared/portable-connectors/http-setup-presentation.js';

type PendingReview = Extract<HttpSetupReview, { status: 'waiting_for_user' }>;

const requestTimeout = 15_000;

export class HttpSetupState {
  #review = $state.raw<PendingReview>();
  #status = $state.raw<HttpSetupStatus | undefined>({ kind: 'loading' });
  #origin = $state('');
  #authenticationType = $state<HttpAuthenticationType>('none');
  #token = $state('');
  #invalidFields = $state.raw<readonly HttpSetupApprovalField[]>([]);
  #notice = $state('');
  #deadline: ReturnType<typeof setTimeout> | undefined;
  #operation: AbortController | undefined;
  #unconfirmed: Readonly<{ origin: string; authenticationType: HttpAuthenticationType }> | undefined;

  constructor(
    private readonly id: string | undefined,
    private readonly api: HttpSetup,
    private readonly openConnector: (connectorId: string) => void
  ) {}

  get status(): HttpSetupStatus | undefined { return this.#status; }
  get origin(): string { return this.#origin; }
  get destination(): string | undefined { return httpsOriginSchema.safeParse(this.#origin).data; }
  get authenticationType(): HttpAuthenticationType { return this.#authenticationType; }
  get token(): string { return this.#token; }
  get originInvalid(): boolean { return this.#invalidFields.includes('origin'); }
  get authenticationInvalid(): boolean { return this.#invalidFields.includes('authentication_type'); }
  get tokenError(): string | undefined {
    if (!this.#invalidFields.includes('bearer_token')) return undefined;
    return 'Enter a valid bearer token without spaces.';
  }
  get notice(): string { return this.#notice; }
  get proposal(): HttpSetupProposal | undefined {
    const review = this.#review;
    if (!review || this.#status) return undefined;
    return {
      connectorName: review.connector_name, connectorId: review.connector_id, revisionId: review.active_revision_id,
      target: review.target_id, purpose: review.description, origin: review.origin, authentication: review.authentication_type
    };
  }

  open = (): void => {
    void this.#read('loading');
  };

  close = (): void => {
    this.#unconfirmed = undefined;
    this.#operation?.abort();
    this.#operation = undefined;
    this.#resetReview();
    this.#status = { kind: 'loading' };
  };

  checkStatus = (): void => {
    void this.#read('checking');
  };

  changeOrigin = (value: string): void => {
    if (!this.proposal || this.#origin === value) return;
    this.#origin = value;
    this.#token = '';
    this.#clearErrors('origin', 'bearer_token');
  };

  changeAuthentication = (value: string): void => {
    if (!this.proposal || this.#authenticationType === value) return;
    const type = httpAuthenticationTypeSchema.safeParse(value);
    if (!type.success) return;
    this.#authenticationType = type.data;
    this.#token = '';
    this.#clearErrors('authentication_type', 'bearer_token');
  };

  changeToken = (value: string): void => {
    if (!this.proposal || this.#authenticationType !== 'bearer') return;
    this.#token = value;
    this.#clearErrors('bearer_token');
  };

  approve = (): void => {
    const id = this.#actionableId();
    if (!id) return;
    const approval = httpSetupApprovalSchema.safeParse(this.#authenticationType === 'bearer'
      ? { origin: this.#origin, authentication_type: 'bearer', bearer_token: this.#token }
      : { origin: this.#origin, authentication_type: 'none' });
    if (!approval.success) {
      this.#invalidFields = [
        ...(!this.destination ? ['origin' as const] : []),
        ...(this.#authenticationType === 'bearer' && !bearerTokenSchema.safeParse(this.#token).success ? ['bearer_token' as const] : [])
      ];
      return;
    }
    this.#token = '';
    this.#invalidFields = [];
    this.#notice = '';
    void this.#completeApproval(this.#run('saving', (signal) => this.api.approve(id, approval.data, signal)));
  };

  async #completeApproval(pending: Promise<HttpSetupResult | undefined>): Promise<void> {
    const result = await pending;
    if ((result?.kind === 'invalid' || result?.kind === 'configuration_failed') && this.#review && this.#unexpired(this.#review)) {
      this.#invalidFields = result.kind === 'invalid' ? result.fields : [];
      this.#notice = result.kind === 'configuration_failed'
        ? 'Nothing was saved. Umbod could not validate the connector’s default configuration. Ask the connector author to check it.'
        : 'The connection was not saved. Check the destination and authentication settings.';
      this.#status = undefined;
      return;
    }
    if (result?.kind === 'unknown' || (result?.kind === 'review' && result.review.status === 'waiting_for_user')) {
      this.#unconfirmed = { origin: this.#origin, authenticationType: this.#authenticationType };
    }
    await this.#finishWrite(result);
  }

  cancel = async (): Promise<void> => {
    const id = this.#actionableId();
    if (!id) return;
    this.#resetReview();
    const result = await this.#run('cancelling', (signal) => this.api.cancel(id, signal));
    await this.#finishWrite(result);
  };

  #clearErrors(...fields: readonly HttpSetupApprovalField[]): void {
    this.#invalidFields = this.#invalidFields.filter((field) => !fields.includes(field));
    this.#notice = '';
  }

  #actionableId(): string | undefined {
    if (!this.#review || this.#status || this.#operation) return undefined;
    if (this.#unexpired(this.#review)) return this.id;
    this.checkStatus();
    return undefined;
  }

  async #finishWrite(result: HttpSetupResult | undefined): Promise<void> {
    if (!result) return;
    if (result.kind === 'unavailable' || (result.kind === 'review' && result.review.status !== 'waiting_for_user')) {
      this.#accept(result);
      return;
    }
    await this.#read('checking');
  }

  async #read(progress: 'loading' | 'checking'): Promise<void> {
    if (this.#operation) return;
    this.#resetReview();
    const id = this.id;
    if (!id) {
      this.#status = { kind: 'unavailable' };
      return;
    }
    const result = await this.#run(progress, (signal) => this.api.get(id, signal));
    if (result) this.#accept(result);
  }

  async #run(
    progress: 'loading' | 'checking' | 'saving' | 'cancelling',
    operation: (signal: AbortSignal) => Promise<HttpSetupResult>
  ): Promise<HttpSetupResult | undefined> {
    const controller = new AbortController();
    this.#operation = controller;
    this.#status = { kind: progress };
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(requestTimeout)]);
    const result = await operation(signal);
    if (this.#operation !== controller) return undefined;
    this.#operation = undefined;
    return result;
  }

  #accept(result: HttpSetupResult): void {
    this.#resetReview();
    const previous = this.#unconfirmed;
    if (result.kind !== 'unknown') this.#unconfirmed = undefined;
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
      case 'needs_attention': this.#status = { kind: 'needs_attention', reason: review.reason }; break;
      case 'waiting_for_user':
        this.#openReview(review);
        if (previous && this.#review) {
          this.#origin = previous.origin;
          this.#authenticationType = previous.authenticationType;
          this.#notice = 'The save was not confirmed. Review the destination and authentication settings before saving again.';
        }
        break;
    }
  }

  #openReview(review: PendingReview): void {
    if (!this.#unexpired(review)) {
      this.#status = { kind: 'needs_attention', reason: 'expired' };
      return;
    }
    this.#review = review;
    this.#origin = review.origin;
    this.#authenticationType = review.authentication_type;
    this.#status = undefined;
    this.#deadline = setTimeout(this.checkStatus, Date.parse(review.expires_at) - Date.now());
  }

  #unexpired(review: PendingReview): boolean {
    return Date.parse(review.expires_at) > Date.now();
  }

  #resetReview(): void {
    clearTimeout(this.#deadline);
    this.#deadline = undefined;
    this.#review = undefined;
    this.#origin = '';
    this.#authenticationType = 'none';
    this.#token = '';
    this.#invalidFields = [];
    this.#notice = '';
  }
}
