import type { Preparation, Reference, Review, WorkspaceReviews } from '#lib/components/deletion-review/domain/review.js';
import { ReviewRequestError } from '#lib/components/deletion-review/infrastructure/client.js';
import { createReviewState } from './create-review-state.js';
import { rejections, type ReviewState } from '#lib/components/deletion-review/review-state.svelte.js';

type Session = Reference & { state: ReviewState };

function preparationFailure(error: unknown): string {
  if (error instanceof ReviewRequestError) {
    if (error.code === 'connector_has_grants') return 'Remove all permission grants for this connector before deleting it.';
    if (error.code === 'connector_changed') return 'The connector changed. Inspect it before requesting deletion again.';
    if (error.code) return rejections[error.code];
  }
  return 'Could not prepare the review. Check your administrator access.';
}

export class DeletionModalState {
  #request?: AbortController;
  #session = $state.raw<Session>();
  #error = $state<string>();

  constructor(
    private readonly reviews: WorkspaceReviews,
    private readonly onclose: (unverified: boolean) => void,
    private readonly ondeleted: () => void
  ) {}

  get session(): Session | undefined { return this.#session; }
  get error(): string | undefined { return this.#error; }
  get deciding(): boolean { return this.#session?.state.deciding ?? false; }

  prepare = async (target: Preparation, onstale?: (message: string) => void): Promise<void> => {
    this.dispose();
    this.#error = undefined;
    this.#session = undefined;
    this.#request = new AbortController();
    const { signal } = this.#request;
    const initial = await this.reviews.prepare(target, signal).catch((error: unknown) => ({
      message: preparationFailure(error), code: error instanceof ReviewRequestError ? error.code : undefined
    }));
    if (signal.aborted) return;
    if ('source' in initial) {
      onstale?.('Provider group mappings already use the built-in default. No changes were made.');
      return;
    }
    if ('message' in initial) {
      if (onstale && (initial.code === 'provider_group_mappings_revision_conflict'
        || initial.code === 'namespace_revision_conflict' || initial.code === 'namespace_root_revision_conflict'
        || initial.code === 'namespace_not_found' || initial.code === 'skill_source_changed' || initial.code === 'skill_source_not_found')) {
        onstale(initial.message);
        return;
      }
      this.#error = initial.message;
      return;
    }
    this.#session = {
      interactionId: initial.interaction_id,
      mechanism: initial.mechanism,
      operation: initial.operation,
      state: createReviewState(this.reviews, {
        initial,
        onfinish: (review: Review, message: string): void => {
          if (signal.aborted) return;
          if (review.status === 'stale') onstale?.(message);
          if (review.status === 'cancelled') this.dismiss();
          if (review.status === 'completed') {
            this.dispose();
            this.ondeleted();
          }
        }
      })
    };
  };

  dismiss = (): void => {
    if (this.deciding || this.#request?.signal.aborted) return;
    const state = this.#session?.state;
    const unverified = !!this.#error || (!!state && !state.ready && state.review?.status !== 'cancelled');
    this.dispose();
    this.onclose(unverified);
  };

  dispose = (): void => {
    this.#request?.abort();
    this.#session?.state.close();
  };
}
