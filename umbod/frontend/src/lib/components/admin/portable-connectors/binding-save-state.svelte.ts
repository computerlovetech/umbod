import type { BindingReviews } from '#lib/admin/portable-connectors/port.js';
import type { PortableConfigurationChanges } from '#lib/admin/portable-connectors/domain/schemas.js';
import type { BindingBatchReview } from '#lib/components/deletion-review/domain/binding-batch.js';
import type { DecisionMarker, DecisionMarkers } from '#lib/components/standalone-setup/decision-markers.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';

type Pending = Readonly<{ review: BindingBatchReview; changes: PortableConfigurationChanges }>;

async function reference(review: BindingBatchReview): Promise<string> {
  const summary = new TextEncoder().encode(JSON.stringify(review.target));
  const digest = await crypto.subtle.digest('SHA-256', summary);
  return `${review.interaction_id}:${btoa(String.fromCharCode(...new Uint8Array(digest)))}`;
}

export class BindingSaveState {
  #pending = $state.raw<Pending>();
  #recovery = $state.raw<DecisionMarker | BindingBatchReview>();
  #opened = false;
  #error = $state<string>();

  constructor(
    private readonly connectorId: string,
    private readonly api: BindingReviews,
    private readonly markers: DecisionMarkers
  ) {}

  get pending(): Pending | undefined { return this.#pending; }
  get uncertain(): boolean { return !!this.#recovery; }
  get cancelling(): boolean { return !!this.#recovery && 'interaction_id' in this.#recovery; }
  get error(): string | undefined { return this.#error; }

  dismiss(): void {
    this.#error = undefined;
    if (this.#pending) void this.decide(false, new AbortController().signal);
  }

  reset(): void {
    this.#error = undefined;
  }

  open(): boolean {
    if (!this.#opened) {
      this.#opened = true;
      const marker = this.markers.pending('decision');
      if (marker?.value) this.#recovery = marker;
    }
    return this.uncertain;
  }

  competing(): boolean {
    if (!this.markers.pending('decision')?.value) return false;
    this.#error = 'Another review is being decided for this connector. Your changes were not submitted.';
    return true;
  }

  async prepare(changes: PortableConfigurationChanges, signal: AbortSignal): Promise<void> {
    try {
      const review = await this.api.prepare(this.connectorId, changes, signal);
      if (!signal.aborted) this.#pending = { review, changes };
    } catch (error) {
      if (!signal.aborted) this.#error = error instanceof HttpError && error.status === 409
        ? 'The configuration changed. Reload before reviewing again.'
        : 'Could not prepare the review. Check settings and re-enter any replacement credentials.';
    }
  }

  async decide(approve: boolean, signal: AbortSignal): Promise<boolean> {
    const pending = this.#pending;
    if (!pending) return false;
    const { review, changes } = pending;
    if (approve) {
      if (this.competing()) return false;
      const target = await reference(review).catch(() => undefined);
      const marker = target && await this.markers.begin('decision', review.expires_at, target, signal);
      if (!marker || signal.aborted) {
        if (marker) await this.markers.clear('decision', marker);
        if (!signal.aborted && !this.competing()) this.#error = 'Could not secure the review. No changes were sent.';
        return false;
      }
      this.#recovery = marker;
    } else {
      this.#recovery = review;
    }
    this.#pending = undefined;
    this.#error = undefined;
    const result = await this.api.decide(review, approve ? changes : 'cancel', signal).catch(() => undefined);
    if (signal.aborted) return false;
    return result ? this.#receive(result, signal) : this.inspect(signal);
  }

  async inspect(signal: AbortSignal): Promise<boolean> {
    const recovery = this.#recovery;
    if (!recovery) return false;
    const interaction = 'interaction_id' in recovery ? recovery.interaction_id : recovery.target.split(':')[0];
    const review = await this.api.inspect(interaction, signal).catch(() => undefined);
    if (!review || signal.aborted) return false;
    return this.#receive(review, signal);
  }

  async #receive(result: BindingBatchReview, signal: AbortSignal): Promise<boolean> {
    const recovery = this.#recovery;
    if (!recovery || result.status === 'pending' || result.status === 'indeterminate' || result.target.connector_id !== this.connectorId) return false;
    if ('interaction_id' in recovery) {
      if (result.interaction_id !== recovery.interaction_id || JSON.stringify(result.target) !== JSON.stringify(recovery.target)) return false;
    } else {
      if (await reference(result).catch(() => undefined) !== recovery.target || signal.aborted) return false;
      await this.markers.clear('decision', recovery);
    }
    if (signal.aborted || this.#recovery !== recovery) return false;
    this.#recovery = undefined;
    if (result.status === 'completed') {
      if (!('interaction_id' in recovery)) return true;
      this.#error = 'The review was already completed. Reload the configuration.';
      return false;
    }
    if (result.status !== 'cancelled') this.#error = result.status === 'stale'
      ? 'Nothing was saved. The configuration changed. Reload before reviewing again.'
      : 'Nothing was saved. Check settings and start a new review.';
    return false;
  }
}
