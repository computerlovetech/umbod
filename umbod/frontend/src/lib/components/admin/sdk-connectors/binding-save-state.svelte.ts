import type { BindingReviews } from '#lib/admin/sdk-connectors/port.js';
import type { SdkConfigurationChanges } from '#lib/admin/sdk-connectors/domain/schemas.js';
import type { BindingBatchReview } from '#lib/components/deletion-review/domain/binding-batch.js';
import type { DecisionMarker, DecisionMarkers } from '#lib/components/standalone-setup/decision-markers.js';
import { bindingUnavailableSchema } from '#lib/admin/sdk-connectors/credential-failure.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';

type Pending = Readonly<{ review: BindingBatchReview; changes: SdkConfigurationChanges }>;

function freezeCommand<T>(value: T): T {
  if (value && typeof value === 'object') {
    for (const child of Object.values(value)) freezeCommand(child);
    Object.freeze(value);
  }
  return value;
}

async function reference(review: BindingBatchReview): Promise<string> {
  const summary = new TextEncoder().encode(JSON.stringify(review.target));
  const digest = await crypto.subtle.digest('SHA-256', summary);
  return `${review.interaction_id}:${btoa(String.fromCharCode(...new Uint8Array(digest)))}`;
}

export class BindingSaveState {
  #pending = $state.raw<Pending>();
  #expiry: ReturnType<typeof setTimeout> | undefined;
  #inspected = $state.raw<BindingBatchReview>();
  #recovery = $state.raw<DecisionMarker | BindingBatchReview>();
  #stale = $state(false);
  #blocked = $state.raw<BindingBatchReview>();
  #error = $state<string>();

  constructor(
    private readonly connectorId: string,
    private readonly api: BindingReviews,
    private readonly markers: DecisionMarkers
  ) {}

  get stale(): boolean { return this.#stale; }
  get blocked(): boolean { return !!this.#blocked; }
  get pending(): Pending | undefined { return this.#pending; }
  get uncertain(): boolean { return !!this.#recovery; }
  get canStop(): boolean { return !!this.#inspected; }
  get cancelling(): boolean { return !!this.#recovery && 'interaction_id' in this.#recovery; }
  get error(): string | undefined { return this.#error; }

  dismiss(): void {
    this.#error = undefined;
    if (this.#pending || this.#blocked) void this.decide(false, new AbortController().signal);
  }

  reset(): void {
    this.#stale = false;
    this.#error = undefined;
  }

  open(): boolean {
    if (!this.#recovery) {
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

  async prepare(changes: SdkConfigurationChanges, signal: AbortSignal): Promise<void> {
    if (signal.aborted || this.#pending || this.#recovery || this.#blocked) return;
    const intent = freezeCommand(structuredClone(changes));
    const review = await this.api.prepare(this.connectorId, intent, signal);
    if (signal.aborted) return;
    this.#pending = { review, changes: intent };
    this.#expiry = setTimeout((): void => {
      this.#pending = undefined;
      this.#error = 'The review expired. Re-enter any replacement credentials and start a new review.';
    }, Math.max(0, Date.parse(review.expires_at) - Date.now()));
  }

  async decide(approve: boolean, signal: AbortSignal): Promise<boolean> {
    if (!approve && this.#inspected) return this.#stop(this.#inspected, signal);
    const pending = this.#pending;
    const review = pending?.review ?? this.#blocked;
    if (signal.aborted || !review || (approve && !pending)) return false;
    clearTimeout(this.#expiry);
    this.#pending = undefined;
    this.#blocked = review;
    if (approve) {
      if (this.competing()) return false;
      const target = await reference(review).catch(() => undefined);
      const marker = target && await this.markers.begin('decision', review.expires_at, target, signal);
      if (!marker || signal.aborted || this.#blocked !== review) {
        if (marker) await this.markers.clear('decision', marker);
        if (!signal.aborted && !this.competing()) this.#error = 'Could not secure the review. No changes were sent.';
        return false;
      }
      this.#recovery = marker;
    } else {
      this.#recovery = review;
    }
    this.#blocked = undefined;
    this.#error = undefined;
    let result: BindingBatchReview;
    try {
      result = await this.api.decide(review, approve && pending ? pending.changes : 'cancel', signal);
    } catch (error) {
      if (signal.aborted) return false;
      const marker = this.#recovery;
      if (approve && !('interaction_id' in marker) && (error instanceof AuthenticationRequiredError ||
          (error instanceof HttpError && ([401, 403, 404, 409, 422].includes(error.status) || bindingUnavailableSchema.safeParse(error.body).success)))) {
        await this.markers.clear('decision', marker);
        if (!signal.aborted && this.#recovery === marker) this.#recovery = undefined;
        throw error;
      }
      return this.inspect(signal);
    }
    if (signal.aborted) return false;
    return this.#receive(result, signal);
  }

  async #stop(review: BindingBatchReview, signal: AbortSignal): Promise<boolean> {
    this.#inspected = undefined;
    const result = await this.api.decide(review, 'cancel', signal).catch(() => undefined);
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
    if (!recovery || result.target.connector_id !== this.connectorId) return false;
    if ('interaction_id' in recovery) {
      if (result.interaction_id !== recovery.interaction_id || JSON.stringify(result.target) !== JSON.stringify(recovery.target)) return false;
    } else {
      if (await reference(result).catch(() => undefined) !== recovery.target || signal.aborted) return false;
    }
    if (signal.aborted || this.#recovery !== recovery) return false;
    if (result.status === 'pending' || result.status === 'indeterminate') {
      this.#inspected = result;
      return false;
    }
    this.#inspected = undefined;
    if (!('interaction_id' in recovery)) await this.markers.clear('decision', recovery);
    if (signal.aborted || this.#recovery !== recovery) return false;
    this.#recovery = undefined;
    if (result.status === 'completed') {
      if (!('interaction_id' in recovery)) return true;
      this.#error = 'The review was already completed. Reload the configuration.';
      return false;
    }
    this.#stale = result.status === 'stale';
    if (result.status !== 'cancelled') this.#error = result.status === 'stale'
      ? 'Nothing was saved. The configuration changed. Reload before reviewing again.'
      : 'Nothing was saved. Check the settings and targets, re-enter any replacement credentials and start a new review.';
    return false;
  }
}
