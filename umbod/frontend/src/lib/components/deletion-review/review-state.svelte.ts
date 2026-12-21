import { SvelteSet } from 'svelte/reactivity';
import { matchesConnector, type Decision, type Reference, type Review, type Reviews } from './domain/review.js';

type Phase = 'loading' | 'ready' | 'submitting' | 'uncertain' | 'unavailable' | 'expired' | 'finished';

const outcomes = {
  completed: 'Connector permanently deleted.',
  declined: 'Deletion declined. This request made no changes.',
  cancelled: 'Deletion cancelled. This request made no changes.',
  expired: 'Review expired. Inspect the connector before requesting deletion again.',
  stale: 'The connector or its permissions changed. Inspect the connector and start a new request.',
  invalid: 'Invalid review. No deletion was made by this request.',
  indeterminate: 'Deletion could not be verified. Inspect the connector inventory before making another request.'
};

const messages = {
  loading: 'Checking deletion status…',
  submitting: 'Recording your decision…',
  uncertain: 'Decision not confirmed. Check status and inspect the connector inventory before making another request.',
  unavailable: 'Review unavailable. Check your administrator access and the review link.',
  expired: 'Review deadline passed. Check status to verify the outcome.',
  ready: 'Deletion is permanent and cannot be undone.'
};

interface PreparedReview {
  initial: Review;
  onfinish: (review: Review) => void;
}

export class ReviewState {
  #review = $state.raw<Review>();
  #phase = $state<Phase>('loading');
  #reference?: Reference;
  #request?: AbortController;
  #refresh?: ReturnType<typeof setTimeout>;
  #expiry?: ReturnType<typeof setTimeout>;
  #submitted = new SvelteSet<string>();
  #seeded = false;

  constructor(private readonly reviews: Reviews, private readonly prepared?: PreparedReview) {}

  get deciding(): boolean {
    return this.#phase === 'submitting'
      || (this.#phase === 'loading' && !!this.#reference && this.#submitted.has(this.#reference.interactionId));
  }

  get review(): Review | undefined { return this.#review; }
  get ready(): boolean { return this.#phase === 'ready'; }
  get canCheck(): boolean { return ['uncertain', 'unavailable', 'expired'].includes(this.#phase); }

  get message(): string {
    if (this.#phase !== 'finished') return messages[this.#phase];
    const status = this.#review?.status;
    return status && status !== 'pending' ? outcomes[status] : messages.uncertain;
  }

  open = (reference: Reference): void => {
    this.close();
    this.#reference = reference;
    if (this.prepared && !this.#seeded) {
      this.#seeded = true;
      this.#receive(reference, this.prepared.initial);
      return;
    }
    void this.check();
  };

  close = (): void => {
    this.#reference = undefined;
    this.#request?.abort();
    this.#reset('loading');
  };

  check = async (): Promise<void> => {
    const reference = this.#reference;
    if (!reference || this.#phase === 'submitting') return;
    if (!this.ready) this.#reset('loading');
    const signal = this.#begin();
    const result = await this.reviews.inspect(reference, signal).catch(() => undefined);
    if (!signal.aborted) this.#receive(reference, result);
  };

  decide = async (decision: Decision): Promise<void> => {
    const reference = this.#reference;
    if (!reference || !this.ready || !this.#review) return;
    if (Date.now() >= this.#deadline(this.#review)) {
      this.#reset('expired');
      return;
    }
    this.#submitted.add(reference.interactionId);
    this.#reset('submitting');
    const signal = this.#begin();
    const result = await this.reviews.decide(reference, decision, signal).catch(() => undefined);
    if (signal.aborted) return;
    this.#receive(reference, result);
    if (!result || result.status === 'pending') await this.check();
  };

  #begin(): AbortSignal {
    this.#request?.abort();
    this.#request = new AbortController();
    return this.#request.signal;
  }

  #reset(phase: Phase): void {
    this.#clearTimers();
    this.#phase = phase;
    this.#review = undefined;
  }

  #clearTimers(): void {
    clearTimeout(this.#refresh);
    clearTimeout(this.#expiry);
  }

  #receive(reference: Reference, review: Review | undefined): void {
    const submitted = this.#submitted.has(reference.interactionId);
    if (!review || (this.prepared && !matchesConnector(review.target, this.prepared.initial.target))) {
      this.#reset(submitted ? 'uncertain' : 'unavailable');
      return;
    }
    this.#review = review;
    if (review.status !== 'pending') {
      this.#clearTimers();
      this.#phase = 'finished';
      this.prepared?.onfinish(review);
      return;
    }
    if (submitted) {
      this.#phase = 'uncertain';
      return;
    }
    this.#schedule(this.#deadline(review));
  }

  #deadline(review: Review): number {
    const deadline = Date.parse(review.expires_at);
    return this.prepared ? Math.min(deadline, Date.parse(this.prepared.initial.expires_at)) : deadline;
  }

  #schedule(deadline: number): void {
    this.#clearTimers();
    const remaining = deadline - Date.now();
    if (remaining <= 0) {
      this.#phase = 'expired';
      return;
    }
    this.#phase = 'ready';
    this.#expiry = setTimeout((): void => {
      this.#reset('expired');
      void this.check();
    }, remaining);
    if (remaining > 10_000) this.#refresh = setTimeout((): void => { void this.check(); }, 10_000);
  }
}
