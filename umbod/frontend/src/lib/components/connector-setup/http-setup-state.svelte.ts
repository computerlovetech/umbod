import { httpTargetInput } from '#lib/admin/portable-connectors/domain/http-authentication.js';
import { httpSetupApprovalSchema, type HttpSetupReview } from '#lib/admin/portable-connectors/domain/http-setup.js';
import { TargetDraft, type Destination } from './target-draft.svelte.js';
import type { HttpSetup, HttpSetupResult } from '#lib/admin/portable-connectors/http-setup-port.js';
import { ConfigurationDraft, type RuntimeField } from '#lib/components/domains/connectors/portable/configuration-draft.js';
import type { HttpSetupProposal, HttpSetupStatus } from '#lib/components/domains/connectors/portable/http-setup-presentation.js';

type PendingReview = Extract<HttpSetupReview, { status: 'waiting_for_user' }>;

type ReviewedSetup = Readonly<{
  setupId: string;
  connectorId: string;
  revisionId: string;
  name: string;
  expiresAt: number;
}>;

type Publication = ReviewedSetup & Readonly<{
  status: 'ready' | 'publishing' | Awaited<ReturnType<HttpSetup['publish']>>;
}>;

const requestTimeout = 15_000;

export class HttpSetupState {
  #publication = $state.raw<Publication>();
  #review = $state.raw<PendingReview>();
  #status = $state.raw<HttpSetupStatus | undefined>({ kind: 'loading' });
  targets = $state.raw<readonly TargetDraft[]>([]);
  #configuration = $state.raw(new ConfigurationDraft({}));
  #submitted = $state(false);
  #notice = $state('');
  #deadline: ReturnType<typeof setTimeout> | undefined;
  #operation: AbortController | undefined;
  #retryDraft: Readonly<{
    identity: ReviewedSetup;
    destinations: Readonly<Record<string, Destination>>;
    configuration: ConfigurationDraft;
  }> | undefined;

  constructor(
    private readonly id: string | undefined,
    private readonly api: HttpSetup,
    private readonly openConnector: (connectorId: string) => void
  ) {}

  get publication(): Publication | undefined { return this.#publication; }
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
    this.#publication = undefined;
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
    const review = this.#review;
    if (!id || !review) return;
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
    const identity: ReviewedSetup = {
      setupId: id, connectorId: review.connector_id, revisionId: review.active_revision_id,
      name: review.connector_name, expiresAt: Date.parse(review.expires_at)
    };
    void this.#run('saving', (signal) => this.api.approve(id, approval.data, signal),
      (result) => this.#completeApproval(result, identity));
  };

  #completeApproval(result: HttpSetupResult, identity: ReviewedSetup): void {
    if (result.kind === 'invalid' && this.#review && this.#unexpired(this.#review)) {
      for (const target of this.targets) target.reject(result.fields);
      this.#notice = result.fields.some((location) => location[1] === 'configuration') || !this.targets.length
        ? 'Nothing was saved. Umbod could not validate the connector configuration. Review the settings and try again.'
        : 'The connection was not saved. Check the connection settings.';
      this.#status = undefined;
      return;
    }
    if (result.kind === 'unknown' || (result.kind === 'review' && result.review.status === 'waiting_for_user')) {
      this.#retryDraft = {
        identity,
        destinations: Object.fromEntries(this.targets.map((target) => [target.proposal.target_id, target.settings])),
        configuration: this.#configuration
      };
    }
    if (result.kind === 'review') {
      this.#accept(result, identity);
      return;
    }
    this.#finishWrite(result);
  }

  publish = (): void => {
    const saved = this.#publication;
    if (!saved || saved.status !== 'ready' || this.#operation || saved.setupId !== this.id) return;
    if (saved.expiresAt <= Date.now()) {
      this.#publication = undefined;
      this.#status = { kind: 'needs_attention', reason: 'expired' };
      return;
    }
    this.#publication = { ...saved, status: 'publishing' };
    void this.#request(
      (signal) => this.api.publish(saved.setupId, saved.connectorId, saved.revisionId, signal),
      'unknown',
      (status) => { this.#publication = { ...saved, status }; }
    );
  };

  finish = (): void => {
    const saved = this.#publication;
    if (!saved || this.#operation || saved.status === 'publishing') return;
    this.#publication = undefined;
    this.#openConnector(saved.connectorId);
  };

  cancel = (): void => {
    const id = this.#actionableId();
    if (!id) return;
    this.#resetReview();
    void this.#run('cancelling', (signal) => this.api.cancel(id, signal), (result) => this.#finishWrite(result));
  };

  #actionableId(): string | undefined {
    if (!this.#review || this.#status || this.#operation) return undefined;
    if (this.#unexpired(this.#review)) return this.id;
    this.checkStatus();
    return undefined;
  }

  #finishWrite(result: HttpSetupResult): void {
    if (result.kind === 'unavailable' || (result.kind === 'review' && result.review.status !== 'waiting_for_user')) {
      this.#accept(result);
      return;
    }
    void this.#read('checking');
  }

  async #read(progress: 'loading' | 'checking'): Promise<void> {
    if (this.#operation || this.#publication) return;
    this.#resetReview();
    const id = this.id;
    if (!id) {
      this.#status = { kind: 'unavailable' };
      return;
    }
    await this.#run(progress, (signal) => this.api.get(id, signal), (result) => this.#accept(result, this.#retryDraft?.identity));
  }

  async #run(
    progress: 'loading' | 'checking' | 'saving' | 'cancelling',
    operation: (signal: AbortSignal) => Promise<HttpSetupResult>,
    complete: (result: HttpSetupResult) => void
  ): Promise<void> {
    this.#status = { kind: progress };
    await this.#request(operation, { kind: 'unknown' }, complete);
  }

  async #request<T>(operation: (signal: AbortSignal) => Promise<T>, unknown: T, complete: (result: T) => void): Promise<void> {
    const controller = new AbortController();
    this.#operation = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(requestTimeout)]);
    const result = await operation(signal).catch((): T => unknown);
    if (this.#operation !== controller) return;
    this.#operation = undefined;
    complete(signal.aborted ? unknown : result);
  }

  #openConnector(connectorId: string): void {
    this.#status = { kind: 'opening' };
    this.openConnector(connectorId);
  }

  #accept(result: HttpSetupResult, identity?: ReviewedSetup): void {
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
        if (!identity) {
          this.#openConnector(review.connector_id);
        } else if (identity.setupId !== this.id || identity.connectorId !== review.connector_id) {
          this.#status = { kind: 'unavailable' };
        } else if (identity.expiresAt <= Date.now()) {
          this.#status = { kind: 'needs_attention', reason: 'expired' };
        } else {
          this.#publication = { ...identity, status: 'ready' };
          this.#status = undefined;
        }
        break;
      case 'needs_attention': this.#status = { kind: 'needs_attention', reason: review.reason }; break;
      case 'waiting_for_user':
        if (identity && (identity.connectorId !== review.connector_id || identity.revisionId !== review.active_revision_id)) {
          this.#status = { kind: 'needs_attention', reason: 'revision_changed' };
          return;
        }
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
