import { SvelteMap } from 'svelte/reactivity';
import { sdkSetupApprovalSchema, type SdkSetupReview } from '#lib/admin/sdk-connectors/domain/sdk-setup.js';
import { setupTargets, type Retry } from './setup-targets.js';
import type { SdkSetup, SdkSetupResult } from '#lib/admin/sdk-connectors/sdk-setup-port.js';
import { ConfigurationDraft, type RuntimeField } from '#lib/components/domains/connectors/sdk/configuration-draft.js';
import type { SdkSetupProposal, SdkSetupStatus } from '#lib/components/domains/connectors/sdk/sdk-setup-presentation.js';

type PendingReview = Extract<SdkSetupReview, { status: 'waiting_for_user' }>;

type ReviewedSetup = Readonly<{
  setupId: string;
  connectorId: string;
  revisionId: string;
  name: string;
  published: boolean;
  expiresAt: number;
}>;

type Publication = ReviewedSetup & Readonly<{
  status: 'ready' | 'publishing' | Awaited<ReturnType<SdkSetup['publish']>>;
}>;

const requestTimeout = 15_000;

export class SdkSetupState {
  #publication = $state.raw<Publication>();
  #review = $state.raw<PendingReview>();
  #status = $state.raw<SdkSetupStatus | undefined>({ kind: 'loading' });
  targets = $state.raw<ReturnType<typeof setupTargets>>([]);
  #configuration = $state.raw(new ConfigurationDraft({}));
  #submitted = $state(false);
  #notice = $state('');
  #deadline: ReturnType<typeof setTimeout> | undefined;
  #operation: AbortController | undefined;
  #retryDraft: Readonly<{
    identity: ReviewedSetup;
    retry: Retry;
    configuration: ConfigurationDraft;
  }> | undefined;

  constructor(
    private readonly id: string | undefined,
    private readonly api: SdkSetup,
    private readonly openConnector: (connectorId: string) => void
  ) {}

  get publication(): Publication | undefined { return this.#publication; }
  get status(): SdkSetupStatus | undefined { return this.#status; }
  get notice(): string { return this.#notice; }
  get proposal(): SdkSetupProposal | undefined {
    const review = this.#review;
    if (!review || this.#status) return undefined;
    return {
      connectorName: review.connector_name, connectorId: review.connector_id, revisionId: review.active_revision_id,
      hasTargets: this.targets.some(({ draft }) => draft.populated)
    };
  }

  get published(): boolean { return this.#review?.published === true; }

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
    const errors = this.targets.map(({ draft }) => draft.validate());
    if (errors.some((error) => error !== undefined)) {
      this.#notice = errors.filter(Boolean).join(' ');
      return;
    }
    const approval = sdkSetupApprovalSchema.safeParse(
      this.targets.reduce((input, { draft }) => ({ ...input, ...draft.approval() }), { configuration })
    );
    if (!approval.success) return;
    for (const { draft } of this.targets) draft.clear();
    this.#notice = '';
    const identity: ReviewedSetup = {
      setupId: id, connectorId: review.connector_id, revisionId: review.active_revision_id,
      name: review.connector_name, published: review.published, expiresAt: Date.parse(review.expires_at)
    };
    void this.#run('saving', (signal) => this.api.approve(id, approval.data, signal),
      (result) => this.#completeApproval(result, identity));
  };

  #completeApproval(result: SdkSetupResult, identity: ReviewedSetup): void {
    if (result.kind === 'check_unavailable' && this.#review && this.#unexpired(this.#review)) {
      this.#notice = 'Nothing was saved. Try again later and re-enter any replacement credentials.';
      this.#status = undefined;
      return;
    }
    if (result.kind === 'invalid' && this.#review && this.#unexpired(this.#review)) {
      for (const { draft } of this.targets) draft.reject(result.fields);
      this.#notice = result.fields.some((location) => location[1] === 'configuration') || !this.targets.some(({ draft }) => draft.populated)
        ? 'Nothing was saved. Umbod could not validate the connector configuration. Review the settings and try again.'
        : 'The connection was not saved. Check the connection settings.';
      this.#status = undefined;
      return;
    }
    if (result.kind === 'unknown' || (result.kind === 'review' && result.review.status === 'waiting_for_user')) {
      this.#retryDraft = {
        identity,
        retry: new SvelteMap(this.targets.map(({ kind, draft }) => [kind, draft.retry()])),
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

  #finishWrite(result: SdkSetupResult): void {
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
    operation: (signal: AbortSignal) => Promise<SdkSetupResult>,
    complete: (result: SdkSetupResult) => void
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

  #accept(result: SdkSetupResult, identity?: ReviewedSetup): void {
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
        } else if (review.published || identity.published) {
          this.#openConnector(review.connector_id);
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
        if (identity && identity.published !== review.published) {
          this.#status = { kind: 'needs_attention', reason: 'configuration_changed' };
          return;
        }
        this.#openReview(review, previous?.retry);
        if (previous && this.#review) {
          if (this.fields.length) this.#configuration = previous.configuration;
          this.#notice = 'The save was not confirmed. Review the settings before saving again.';
        }
        break;
    }
  }

  #openReview(review: PendingReview, retry: Retry | undefined): void {
    if (!this.#unexpired(review)) {
      this.#status = { kind: 'needs_attention', reason: 'expired' };
      return;
    }
    this.#review = review;
    this.#configuration = new ConfigurationDraft(review.configuration);
    this.targets = setupTargets(review, this.#clearNotice, retry);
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
    for (const { draft } of this.targets) draft.clear();
    this.targets = [];
    this.#notice = '';
  }
}
