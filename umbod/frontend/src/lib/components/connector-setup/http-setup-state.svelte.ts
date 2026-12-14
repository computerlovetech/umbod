import { httpTargetInput } from '#lib/admin/portable-connectors/domain/http-authentication.js';
import { httpSetupApprovalSchema, type HttpSetupReview } from '#lib/admin/portable-connectors/domain/http-setup.js';
import { TargetDraft, type Destination } from './target-draft.svelte.js';
import type { HttpSetup, HttpSetupResult } from '#lib/admin/portable-connectors/http-setup-port.js';
import { ConfigurationDraft, type RuntimeField } from '#lib/components/shared/portable-connectors/configuration-draft.js';
import type { HttpSetupProposal, HttpSetupStatus } from '#lib/components/shared/portable-connectors/http-setup-presentation.js';

type PendingReview = Extract<HttpSetupReview, { status: 'waiting_for_user' }>;

const requestTimeout = 15_000;

export class HttpSetupState {
  #review = $state.raw<PendingReview>();
  #status = $state.raw<HttpSetupStatus | undefined>({ kind: 'loading' });
  targets = $state.raw<readonly TargetDraft[]>([]);
  #configuration = $state.raw(new ConfigurationDraft({}));
  #submitted = $state(false);
  #notice = $state('');
  #deadline: ReturnType<typeof setTimeout> | undefined;
  #operation: AbortController | undefined;
  #retryDraft: Readonly<{
    destinations: Readonly<Record<string, Destination>>;
    configuration: ConfigurationDraft;
  }> | undefined;

  constructor(
    private readonly id: string | undefined,
    private readonly api: HttpSetup,
    private readonly openConnector: (connectorId: string) => void
  ) {}

  get status(): HttpSetupStatus | undefined { return this.#status; }
  get notice(): string { return this.#notice; }
  get proposal(): HttpSetupProposal | undefined {
    const review = this.#review;
    if (!review || this.#status) return undefined;
    return {
      connectorName: review.connector_name, connectorId: review.connector_id, revisionId: review.active_revision_id,
      hasTargets: review.http_targets.length > 0
    };
  }

  get fields(): readonly RuntimeField[] { return this.#review?.configuration_fields ?? []; }

  value(field: RuntimeField): string | undefined {
    return this.#configuration.value(field);
  }

  errorFor(field: RuntimeField): string | undefined {
    return this.#submitted ? this.#configuration.errorFor(field) : undefined;
  }

  change = (field: RuntimeField, value: string | undefined): void => {
    if (!this.proposal) return;
    this.#configuration = this.#configuration.change(field, value);
    this.#notice = '';
  };

  open = (): void => {
    void this.#read('loading');
  };

  close = (): void => {
    this.#retryDraft = undefined;
    this.#operation?.abort();
    this.#operation = undefined;
    this.#resetReview();
    this.#status = { kind: 'loading' };
  };

  checkStatus = (): void => {
    void this.#read('checking');
  };

  #clearNotice = (): void => {
    this.#notice = '';
  };

  approve = (): void => {
    const id = this.#actionableId();
    if (!id) return;
    this.#submitted = true;
    const configuration = this.#configuration.validate(this.fields);
    for (const target of this.targets) target.validate();
    if (this.targets.some((target) => !target.valid)) {
      if (this.targets.some((target) => target.authenticationType === 'oauth2' && !target.valid)) {
        this.#notice = 'Check the OAuth2 endpoint, scopes, client ID and client secret.';
      }
      return;
    }
    const approval = httpSetupApprovalSchema.safeParse({
      configuration,
      http_targets: Object.fromEntries(this.targets.map((target) => [target.proposal.target_id, httpTargetInput(target)]))
    });
    if (!approval.success) return;
    for (const target of this.targets) target.clearToken();
    this.#notice = '';
    void this.#completeApproval(this.#run('saving', (signal) => this.api.approve(id, approval.data, signal)));
  };

  async #completeApproval(pending: Promise<HttpSetupResult | undefined>): Promise<void> {
    const result = await pending;
    if (result?.kind === 'invalid' && this.#review && this.#unexpired(this.#review)) {
      for (const target of this.targets) target.reject(result.fields);
      this.#notice = result.fields.some((location) => location[1] === 'configuration') || !this.targets.length
        ? 'Nothing was saved. Umbod could not validate the connector configuration. Review the settings and try again.'
        : 'The connection was not saved. Check the connection settings.';
      this.#status = undefined;
      return;
    }
    if (result?.kind === 'unknown' || (result?.kind === 'review' && result.review.status === 'waiting_for_user')) {
      this.#retryDraft = {
        destinations: Object.fromEntries(this.targets.map((target) => [target.proposal.target_id, target.settings])),
        configuration: this.#configuration
      };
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
    const previous = this.#retryDraft;
    if (result.kind !== 'unknown') this.#retryDraft = undefined;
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
        this.#openReview(review, previous?.destinations);
        if (previous && this.#review) {
          if (this.fields.length) this.#configuration = previous.configuration;
          this.#notice = 'The save was not confirmed. Review the settings before saving again.';
        }
        break;
    }
  }

  #openReview(review: PendingReview, destinations: Readonly<Record<string, Destination>> | undefined): void {
    if (!this.#unexpired(review)) {
      this.#status = { kind: 'needs_attention', reason: 'expired' };
      return;
    }
    this.#review = review;
    this.#configuration = new ConfigurationDraft(review.configuration);
    this.targets = review.http_targets.map((target) => new TargetDraft(target,
      destinations && Object.hasOwn(destinations, target.target_id) ? destinations[target.target_id] : target, this.#clearNotice));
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
    this.#configuration = new ConfigurationDraft({});
    this.#submitted = false;
    for (const target of this.targets) target.clearToken();
    this.targets = [];
    this.#notice = '';
  }
}
