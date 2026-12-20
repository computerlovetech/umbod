import { revisionTargets } from './revision-targets.js';
import type { PortableRevisionApply, PortableRevisionPair, PortableRevisionPin, PortableRevisionReceipt, PortableRevisionReport, PortableRevisionStatus } from '#lib/admin/portable-connectors/domain/revision.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { revisionFailure, revisionFailureCopy, shortRevision, type RevisionFailure, type RevisionRefreshFailure } from './portable-revision-feedback.js';

type RevisionApi = Pick<PortableConnectors, 'getActiveRevision' | 'getRevisionStatus' | 'inspectRevision' | 'applyRevision'>;
type Availability = { phase: 'loading' } | { phase: 'failed'; reason: RevisionFailure } | { phase: 'current'; status: PortableRevisionStatus };
type Inspection = { phase: 'loading'; pair: PortableRevisionPair } |
  { phase: 'failed'; pair: PortableRevisionPair; reason: RevisionFailure } |
  { phase: 'reviewed'; pair: PortableRevisionPair; report: PortableRevisionReport; targets: ReturnType<typeof revisionTargets> };
type Outcome = { kind: 'confirmed' | 'unconfirmed' | 'observed'; candidate: string } |
  { kind: 'refresh'; reason: RevisionRefreshFailure } | { kind: 'rejected' };
type Notice = Readonly<{ kind: 'success' | 'warning'; message: string }>;

function pairFor(status: PortableRevisionStatus): PortableRevisionPair | undefined {
  if (!status.published || !status.authoring_enabled || !status.candidate_revision_id ||
      status.candidate_revision_id === status.active_revision_id) return undefined;
  return Object.freeze({ expected_active_revision_id: status.active_revision_id, candidate_revision_id: status.candidate_revision_id });
}

function samePair(left: PortableRevisionPair, right: PortableRevisionPair | undefined): boolean {
  return left.expected_active_revision_id === right?.expected_active_revision_id &&
    left.candidate_revision_id === right.candidate_revision_id;
}

function acknowledges(connectorId: string, pair: PortableRevisionPair, receipt: PortableRevisionReceipt): boolean {
  return receipt.connector_id === connectorId && receipt.previous_active_revision_id === pair.expected_active_revision_id &&
    receipt.active_revision_id === pair.candidate_revision_id;
}

function outcomeNotice(outcome: Outcome): Notice {
  switch (outcome.kind) {
    case 'confirmed': return { kind: 'success', message: `Revision ${shortRevision(outcome.candidate)} was applied.` };
    case 'observed': return { kind: 'success', message: `The follow-up check showed revision ${shortRevision(outcome.candidate)} was active.` };
    case 'unconfirmed': return { kind: 'warning', message: 'Could not confirm the revision switch. Inspect the current revision before trying again.' };
    case 'rejected': return { kind: 'warning', message: 'The revision was not applied. Inspect the current revision again.' };
    case 'refresh': return { kind: 'warning', message: revisionFailureCopy[outcome.reason] };
  }
}

export class PortableRevisionState {
  #availability = $state.raw<Availability>({ phase: 'loading' });
  #inspection = $state.raw<Inspection>();
  #confirmation = $state.raw<PortableRevisionPair>();
  #applying = $state(false);
  #refreshing = $state(false);
  #refreshFailed = $state(false);
  #outcome = $state.raw<Outcome>();
  #fallbackActive = $state<string>();
  #statusRequest: AbortController | undefined;
  #inspectionRequest: AbortController | undefined;
  #switchRequest: AbortController | undefined;
  #disposed = false;
  #openOnLoad = true;

  constructor(
    private readonly connectorId: string,
    private readonly api: RevisionApi,
    private readonly localBusy: () => boolean,
    private readonly refreshDetails: (signal: AbortSignal) => Promise<boolean>,
    private readonly pin?: PortableRevisionPin
  ) {}

  get availability(): Availability { return this.#availability; }
  get inspection(): Inspection | undefined { return this.#inspection; }
  get confirmation(): PortableRevisionPair | undefined { return this.#confirmation; }
  get applying(): boolean { return this.#applying; }
  get refreshing(): boolean { return this.#refreshing; }
  get busy(): boolean { return this.#applying || this.#refreshing; }
  get refreshFailed(): boolean { return this.#refreshFailed; }
  get notice(): Notice | undefined {
    if (this.#outcome) return outcomeNotice(this.#outcome);
    if (this.pin && this.#availability.phase === 'current' && !this.pair) {
      return { kind: 'warning', message: revisionFailureCopy.stale };
    }
    return undefined;
  }
  get activeRevisionId(): string | undefined {
    return this.#availability.phase === 'current' ? this.#availability.status.active_revision_id : this.#fallbackActive;
  }
  get pair(): PortableRevisionPair | undefined {
    if (this.#availability.phase !== 'current') return undefined;
    const pair = pairFor(this.#availability.status);
    if (this.pin && (this.pin.connector !== this.connectorId || !samePair(this.pin, pair))) return undefined;
    return pair;
  }
  get canInspect(): boolean {
    return !!this.pair && !this.#inspection && !this.busy && !this.#refreshFailed && !this.localBusy();
  }
  get canConfirm(): boolean {
    const inspection = this.#inspection;
    return inspection?.phase === 'reviewed' && !inspection.report.blockers.length &&
      this.#matchesReport(inspection.pair, inspection.report) &&
      inspection.targets.every(({ review }) => review.valid) &&
      samePair(inspection.pair, this.pair) && !this.busy && !this.#refreshFailed && !this.localBusy();
  }

  #matchesReport(pair: PortableRevisionPair, report: PortableRevisionReport): boolean {
    return pair.expected_active_revision_id === report.active_revision_id &&
      pair.candidate_revision_id === report.candidate_revision_id &&
      (!this.pin || report.dependencies?.review_id === this.pin.review_id);
  }

  initialize = async (): Promise<void> => {
    if (this.#disposed) return;
    const availability = await this.#loadStatus();
    if (!this.pin || !this.#openOnLoad || availability?.phase !== 'current') return;
    this.#openOnLoad = false;
    await this.inspect();
  };

  reload = async (): Promise<void> => {
    if (this.#disposed || this.busy) return;
    if (this.#refreshFailed) {
      if (!this.localBusy()) await this.#reconcile();
      return;
    }
    await this.#loadStatus();
  };

  inspect = async (): Promise<void> => {
    const pair = this.pair;
    if (!pair || !this.canInspect || this.#disposed) return;
    const request = new AbortController();
    this.#inspectionRequest = request;
    this.#outcome = undefined;
    this.#inspection = { phase: 'loading', pair };
    try {
      const report = await this.api.inspectRevision(this.connectorId, pair, request.signal);
      if (this.#inspectionRequest !== request) return;
      if (!this.#matchesReport(pair, report)) {
        await this.#invalidateAndRefresh('stale');
        return;
      }
      if (this.pin) {
        const status = await this.api.getRevisionStatus(this.connectorId, request.signal);
        if (this.#inspectionRequest !== request) return;
        if (!samePair(pair, pairFor(status))) {
          this.#clearReview();
          this.#availability = { phase: 'current', status };
          return;
        }
      }
      const targets = revisionTargets(report, this.cancelConfirmation);
      this.#inspection = { phase: 'reviewed', pair, report, targets };
    } catch (error) {
      if (this.#inspectionRequest !== request) return;
      await this.#handleInspectionFailure(pair, revisionFailure(error));
    } finally {
      if (this.#inspectionRequest === request) this.#inspectionRequest = undefined;
    }
  };

  openConfirmation = (): void => {
    if (this.canConfirm && this.#inspection) this.#confirmation = this.#inspection.pair;
  };

  cancelConfirmation = (): void => {
    if (!this.#applying) this.#confirmation = undefined;
  };

  closeReview = (): void => {
    if (!this.#applying) this.#clearReview();
  };

  invalidate = (): void => {
    if (this.#disposed || this.busy) return;
    this.#clearReview();
    this.#statusRequest?.abort();
    this.#statusRequest = undefined;
    this.#fallbackActive = undefined;
    this.#availability = { phase: 'loading' };
  };

  confirm = async (): Promise<void> => {
    const pair = this.#confirmation;
    const inspection = this.#inspection;
    if (this.#disposed || !pair || !this.canConfirm || inspection?.phase !== 'reviewed' || pair !== inspection.pair) return;
    const input = inspection.targets.reduce<PortableRevisionApply>((command, { review }) => review.apply(command), pair);
    if (this.pin && (!('review_id' in input) || input.review_id !== this.pin.review_id || !samePair(this.pin, input))) {
      await this.#invalidateAndRefresh('stale');
      return;
    }
    this.#clearCredentials();
    const request = new AbortController();
    this.#switchRequest = request;
    this.#applying = true;
    try {
      const receipt = await this.api.applyRevision(this.connectorId, input, request.signal);
      if (this.#switchRequest !== request) return;
      this.#outcome = { kind: acknowledges(this.connectorId, pair, receipt) ? 'confirmed' : 'unconfirmed', candidate: pair.candidate_revision_id };
    } catch (error) {
      if (this.#switchRequest !== request) return;
      this.#outcome = this.#handleApplyFailure(pair, revisionFailure(error));
    } finally {
      if (this.#switchRequest === request) {
        this.#switchRequest = undefined;
        this.#applying = false;
        this.#clearReview();
      }
    }
    if (this.#outcome && !this.#disposed) await this.#reconcile();
  };

  dispose = (): void => {
    this.#disposed = true;
    this.#switchRequest?.abort();
    this.#switchRequest = undefined;
    this.#statusRequest?.abort();
    this.#statusRequest = undefined;
    this.#clearReview();
  };

  #clearCredentials(): void {
    if (this.#inspection?.phase !== 'reviewed') return;
    for (const { review } of this.#inspection.targets) review.clear();
  }

  #clearReview(): void {
    this.#openOnLoad = false;
    this.#clearCredentials();
    this.#inspectionRequest?.abort();
    this.#inspectionRequest = undefined;
    this.#inspection = undefined;
    this.#confirmation = undefined;
  }

  async #loadStatus(): Promise<Availability | undefined> {
    this.#statusRequest?.abort();
    const request = new AbortController();
    this.#statusRequest = request;
    this.#availability = { phase: 'loading' };
    this.#fallbackActive = undefined;
    try {
      const status = await this.api.getRevisionStatus(this.connectorId, request.signal);
      if (this.#statusRequest !== request) return undefined;
      const inspection = this.#inspection;
      if (inspection && !samePair(inspection.pair, pairFor(status))) {
        this.#clearReview();
        this.#outcome = { kind: 'refresh', reason: 'stale' };
      }
      this.#availability = { phase: 'current', status };
    } catch (error) {
      if (this.#statusRequest !== request) return undefined;
      this.#clearReview();
      this.#availability = { phase: 'failed', reason: revisionFailure(error) };
    } finally {
      if (this.#statusRequest === request) this.#statusRequest = undefined;
    }
    return this.#availability;
  }

  async #handleInspectionFailure(pair: PortableRevisionPair, reason: RevisionFailure): Promise<void> {
    if (reason === 'expired' || reason === 'denied') {
      this.#loseAccess(reason);
    } else if (reason === 'invalid' || reason === 'unavailable') {
      this.#inspection = { phase: 'failed', pair, reason };
    } else {
      await this.#invalidateAndRefresh(reason);
    }
  }

  #handleApplyFailure(pair: PortableRevisionPair, reason: RevisionFailure): Outcome | undefined {
    if (reason === 'expired' || reason === 'denied') {
      this.#loseAccess(reason);
      return undefined;
    }
    if (reason === 'invalid') return { kind: 'rejected' };
    if (reason === 'unavailable') return { kind: 'unconfirmed', candidate: pair.candidate_revision_id };
    return { kind: 'refresh', reason };
  }

  #loseAccess(reason: 'expired' | 'denied'): void {
    this.#statusRequest?.abort();
    this.#statusRequest = undefined;
    this.#clearReview();
    this.#availability = { phase: 'failed', reason };
    this.#fallbackActive = undefined;
  }

  async #invalidateAndRefresh(reason: RevisionRefreshFailure): Promise<void> {
    this.#clearReview();
    this.#outcome = { kind: 'refresh', reason };
    await this.#loadStatus();
  }

  async #reconcile(): Promise<void> {
    const request = new AbortController();
    this.#switchRequest = request;
    this.#refreshing = true;
    this.#refreshFailed = false;
    try {
      const [availability, details] = await Promise.allSettled([this.#loadStatus(), this.refreshDetails(request.signal)]);
      if (this.#switchRequest !== request) return;
      const status = availability.status === 'fulfilled' ? availability.value : undefined;
      this.#refreshFailed = status?.phase !== 'current' || details.status !== 'fulfilled' || !details.value;
      if (status?.phase === 'failed' && status.reason === 'unavailable') await this.#readFallback(request);
      if (this.#switchRequest !== request) return;
      if (this.#outcome?.kind === 'unconfirmed' && this.activeRevisionId === this.#outcome.candidate) {
        this.#outcome = { ...this.#outcome, kind: 'observed' };
      }
    } finally {
      if (this.#switchRequest === request) {
        this.#switchRequest = undefined;
        this.#refreshing = false;
      }
    }
  }

  async #readFallback(request: AbortController): Promise<void> {
    try {
      const active = await this.api.getActiveRevision(this.connectorId, request.signal);
      if (this.#switchRequest === request) this.#fallbackActive = active.active_revision_id;
    } catch (error) {
      const reason = revisionFailure(error);
      if (this.#switchRequest === request && (reason === 'denied' || reason === 'expired')) this.#loseAccess(reason);
    }
  }
}
