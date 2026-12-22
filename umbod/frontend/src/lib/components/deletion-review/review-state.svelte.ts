import { SvelteMap, SvelteSet } from 'svelte/reactivity';
import type { DecisionMarkers } from '../standalone-setup/decision-markers.js';
import { matchesTarget, type Decision, type Inspection, type Review, type Reviews } from './domain/review.js';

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

export const rejections = {
  provider_group_mappings_revision_conflict: 'Provider group mappings changed.',
  portable_connector_not_found: 'This portable connector no longer exists.',
  portable_binding_changed: 'The active revision or HTTP binding changed.',
  skill_source_not_found: 'This skill source no longer exists.',
  skill_source_changed: 'The skill source, preview, publication or grants changed.',
  skill_source_deletion_unavailable: 'Skill source deletion is unavailable right now.',
  namespace_not_found: 'This shared namespace no longer exists.',
  namespace_revision_conflict: 'Namespace policy or group grants changed.',
  namespace_root_revision_conflict: 'Namespace root or description changed.',
  namespace_not_empty: 'This namespace still contains files or folders.',
  namespace_active_uploads: 'This namespace has active uploads. Wait for them to finish or expire.',
  namespace_unavailable: 'This namespace cannot be managed right now.',
  group_not_found: 'This group no longer exists.',
  group_revision_conflict: 'This group changed. Refresh the catalogue before requesting deletion again.',
  group_in_use: 'This group is in use. Remove its references before deleting it.',
  group_mapped: 'This group is mapped to an identity provider.',
  group_deletion_check_unavailable: 'Group deletion checks are unavailable.'
};

const groupMessages = {
  ...outcomes,
  completed: 'Group permanently deleted.',
  expired: 'Review expired. Inspect the group before requesting deletion again.',
  stale: 'The group or its dependencies changed. Inspect the group and start a new request.',
  indeterminate: 'Deletion could not be verified. Inspect the group catalogue before making another request.'
};

const namespaceMessages = {
  ...outcomes,
  completed: 'Shared namespace permanently deleted.',
  expired: 'Review expired. Inspect the namespace before requesting deletion again.',
  stale: 'The namespace changed. Inspect it and start a new request.',
  indeterminate: 'Deletion could not be verified. Inspect the shared namespaces before making another request.'
};

const outcomesByOperation = {
  reset_provider_group_mappings: {
    completed: 'Provider group mappings reset to the built-in default.',
    declined: 'Reset declined. This request made no changes.',
    cancelled: 'Reset cancelled. This request made no changes.',
    expired: 'Review expired. Inspect the mappings before requesting another reset.',
    stale: rejections.provider_group_mappings_revision_conflict,
    invalid: 'Invalid review. This request made no changes.',
    indeterminate: 'Reset could not be verified. Inspect the mappings before making another request.'
  },
  delete_connector: outcomes,
  delete_portable_target_binding: {
    ...outcomes,
    completed: 'HTTP binding permanently deleted.',
    stale: 'The HTTP binding changed. Inspect the connector and start a new request.'
  },
  delete_group: groupMessages,
  delete_namespace: namespaceMessages,
  delete_skill_source: {
    ...outcomes,
    completed: 'Skill source permanently deleted.',
    expired: 'Review expired. Inspect the skill source before requesting deletion again.',
    stale: 'The skill source changed. Inspect it and start a new request.',
    indeterminate: 'Deletion could not be verified. Inspect the skill sources before making another request.'
  }
};

const messages = {
  loading: 'Checking review status…',
  submitting: 'Recording your decision…',
  uncertain: 'Decision not confirmed. Check status before making another request.',
  unavailable: 'Review unavailable. Check your administrator access and the review link.',
  expired: 'Review deadline passed. Check status to verify the outcome.',
  ready: 'Deletion is permanent and cannot be undone.'
};

export interface PreparedReview {
  initial: Review;
  onfinish: (review: Review, message: string) => void;
}

export class ReviewState {
  #review = $state.raw<Review>();
  #phase = $state<Phase>('loading');
  #reference?: Inspection;
  #targets = new SvelteMap<string, Review['target']>();
  #request?: AbortController;
  #refresh?: ReturnType<typeof setTimeout>;
  #expiry?: ReturnType<typeof setTimeout>;
  #submitted = new SvelteSet<string>();
  #seeded = false;

  constructor(private readonly reviews: Reviews, private readonly markers: DecisionMarkers, private readonly prepared?: PreparedReview) {}

  get deciding(): boolean {
    return this.#phase === 'submitting'
      || (this.#phase === 'loading' && !!this.#reference && this.#submitted.has(this.#reference.interactionId));
  }

  get review(): Review | undefined { return this.#review; }
  get ready(): boolean { return this.#phase === 'ready'; }
  get canCheck(): boolean { return ['uncertain', 'unavailable', 'expired'].includes(this.#phase); }

  get message(): string {
    if (this.ready && this.#review?.operation === 'reset_provider_group_mappings') return 'The saved override will be permanently removed.';
    if (this.#phase !== 'finished') return messages[this.#phase];
    const status = this.#review?.status;
    if (this.#review && 'rejection' in this.#review && status === 'stale' && this.#review.rejection) {
      return `${rejections[this.#review.rejection]} A new request is required.`;
    }
    return this.#review && status && status !== 'pending' ? outcomesByOperation[this.#review.operation][status] : messages.uncertain;
  }

  open = (reference: Inspection): void => {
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
    const { expires_at, operation } = this.#review;
    this.#submitted.add(reference.interactionId);
    this.#reset('submitting');
    const signal = this.#begin();
    const marker = await this.markers.begin(reference.interactionId, expires_at, '', signal);
    if (signal.aborted) {
      if (marker) await this.markers.clear(reference.interactionId, marker);
      return;
    }
    if (!marker) {
      this.#reset('uncertain');
      await this.check();
      return;
    }
    const result = await this.reviews.decide({ ...reference, operation }, decision, signal).catch(() => undefined);
    if (signal.aborted) return;
    this.#receive(reference, result);
    if (this.canCheck) await this.check();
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

  #receive(reference: Inspection, review: Review | undefined): void {
    const submitted = this.#submitted.has(reference.interactionId) || !!this.markers.pending(reference.interactionId);
    const target = this.#targets.get(reference.interactionId);
    if (!review || (target && !matchesTarget(review.target, target))) {
      this.#reset(submitted ? 'uncertain' : 'unavailable');
      return;
    }
    if (!target) this.#targets.set(reference.interactionId, review.target);
    this.#reference = { ...reference, operation: review.operation };
    this.#review = review;
    if (review.status !== 'pending') {
      this.#clearTimers();
      this.#phase = 'finished';
      this.prepared?.onfinish(review, this.message);
      return;
    }
    if (submitted) {
      this.#clearTimers();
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
