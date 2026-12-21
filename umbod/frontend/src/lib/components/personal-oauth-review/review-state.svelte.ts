import { SvelteMap } from 'svelte/reactivity';
import type { PersonalSaveResult } from '#lib/admin/personal-mcp-servers/domain/setup.js';
import { setupGuidance } from '../admin/personal-mcp-servers/setup-guidance.js';
import type { DecisionMarker, DecisionMarkers } from '../standalone-setup/decision-markers.js';
import { referenceSchema, type PersonalReviews, type Reference, type Review, type Save } from './domain/review.js';
import { ReviewForm } from './review-form.svelte.js';

const outcomes = {
  ready: 'OAuth is ready. Publication is separate.',
  required: 'OAuth setup still needs a check.',
  in_progress: 'The OAuth check is in progress.',
  changes_required: 'OAuth settings need changes.',
  failed: 'The OAuth check failed.',
  unavailable: 'OAuth checks are unavailable.',
  refresh_required: 'Reload the connector to see its current OAuth status.'
};

export class PersonalReviewState {
  #submitted = new SvelteMap<string, DecisionMarker>();
  #reference?: Reference;
  #request?: AbortController;
  #expiry?: ReturnType<typeof setTimeout>;
  #form = $state.raw<ReviewForm>();
  #message = $state('');
  #connector = $state('');
  #canCheck = $state(false);

  constructor(private readonly api: PersonalReviews, private readonly markers: DecisionMarkers) {}

  get form(): ReviewForm | undefined { return this.#form; }
  get message(): string { return this.#message; }
  get connector(): string { return this.#connector; }
  get canCheck(): boolean { return this.#canCheck; }

  open = (reference: Reference): void => {
    this.close();
    if (!referenceSchema.safeParse(reference).success) return;
    this.#reference = reference;
    void this.check();
  };

  close = (): void => {
    this.#request?.abort();
    this.#reference = undefined;
    this.#connector = '';
    this.reset('Review unavailable.');
  };

  private reset(message: string, canCheck = false): void {
    clearTimeout(this.#expiry);
    this.#form?.dispose();
    this.#form = undefined;
    this.#message = message;
    this.#canCheck = canCheck;
  }

  private begin(): AbortSignal {
    this.#request?.abort();
    this.#request = new AbortController();
    return this.#request.signal;
  }

  check = (): Promise<void> => this.refresh();

  private async refresh(rejection?: string): Promise<void> {
    const reference = this.#reference;
    if (!reference) return;
    this.reset('Checking review status…');
    const signal = this.begin();
    const result = await this.api.inspect(reference, signal).catch(() => undefined);
    if (signal.aborted) return;
    const marker = this.#submitted.get(reference.setupId) ?? this.markers.pending(reference.setupId);
    const target = marker?.target;
    if (result?.status === 'needs_attention' || (result?.status === 'registered' && (!target || target === result.connector_id))) {
      return this.finish(result);
    }
    if (marker) {
      const released = rejection && result?.status === 'waiting_for_user' && target === result.connector_id
        && await this.markers.clear(reference.setupId, marker);
      if (signal.aborted) return;
      if (!released) {
        return this.reset('Decision not confirmed. Check status before taking further action.', true);
      }
      this.#submitted.delete(reference.setupId);
    }
    if (result?.status !== 'waiting_for_user') return this.reset('Review unavailable. Check your administrator access.', true);
    const remaining = Date.parse(result.expires_at) - Date.now();
    if (remaining <= 0) return this.reset('This review has expired.', true);
    this.#message = rejection ?? '';
    this.#form = new ReviewForm(result, this.api.discovery, (): void => this.reset('Administrator access was lost.'));
    this.#expiry = setTimeout((): void => this.reset('This review has expired.', true), remaining);
  }

  private release(setupId: string): void {
    const marker = this.#submitted.get(setupId) ?? this.markers.pending(setupId);
    this.#submitted.delete(setupId);
    if (marker) void this.markers.clear(setupId, marker);
  }

  private finish(result: Exclude<Review, { status: 'waiting_for_user' }>): void {
    this.release(result.setup_id);
    if (result.status === 'registered') {
      this.#connector = result.connector_id;
      this.reset('Registration confirmed. Check the connector for its current OAuth status.');
    } else {
      this.reset(result.reason === 'cancelled' ? 'Setup cancelled.' : 'This review is no longer active.');
    }
  }

  private saved(result: PersonalSaveResult, connectorId: string): void {
    this.#connector = connectorId;
    const guidance = result.outcome === 'refresh_required' ? '' : setupGuidance(result);
    this.reset([outcomes[result.outcome], guidance].join(' ').trim());
  }

  decide = async (choice: 'save' | 'cancel'): Promise<void> => {
    const reference = this.#reference;
    const form = this.#form;
    if (!reference || !form || this.#submitted.has(reference.setupId)) return;
    if (Date.now() >= Date.parse(form.review.expires_at)) return this.reset('This review has expired.', true);
    const input = choice === 'save' ? form.input() : undefined;
    if (choice === 'save' && !input) {
      form.clear();
      this.#message = 'Check the required fields, requested scopes and client settings.';
      return;
    }
    const { connector_id: target, expires_at } = form.review;
    this.reset('Recording your decision…');
    const signal = this.begin();
    const marker = await this.markers.begin(reference.setupId, expires_at, target, signal);
    if (signal.aborted || Date.now() >= Date.parse(expires_at)) {
      if (marker) void this.markers.clear(reference.setupId, marker);
      if (!signal.aborted) this.reset('This review has expired.', true);
      return;
    }
    if (!marker) return this.reset('Cannot safely record another decision. Check review status and browser storage access.', true);
    this.#submitted.set(reference.setupId, marker);
    const result: Save | Review | undefined = await (input
      ? this.api.save(reference, input, signal)
      : this.api.cancel(reference, signal)).catch(() => undefined);
    if (signal.aborted) return;
    if (!result) return this.check();
    if ('status' in result) return result.status === 'needs_attention' ? this.finish(result) : this.check();
    if (result.outcome !== 'rejected') {
      const id = result.outcome === 'refresh_required' ? result.connector_id : result.connector.connector_id;
      if (target && id !== target) return this.check();
      this.release(reference.setupId);
      return this.saved(result, id);
    }
    return this.refresh(result.message);
  };
}
