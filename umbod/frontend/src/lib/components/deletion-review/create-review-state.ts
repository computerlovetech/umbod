import { ReviewApi } from './infrastructure/client.js';
import { HttpTransport } from '#lib/admin/infrastructure/http-transport.js';
import { ReviewState } from './review-state.svelte.js';

export function createReviewApi(): ReviewApi {
  return new ReviewApi(new HttpTransport({}));
}

export function createReviewState(): ReviewState {
  return new ReviewState(createReviewApi());
}
