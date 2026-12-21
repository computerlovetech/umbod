import { ReviewApi } from './infrastructure/client.js';
import { PrivateTransport } from './infrastructure/private-transport.js';
import { ReviewState } from './review-state.svelte.js';

export function createReviewApi(): ReviewApi {
  return new ReviewApi(new PrivateTransport(globalThis.fetch.bind(globalThis)));
}

export function createReviewState(): ReviewState {
  return new ReviewState(createReviewApi().reviews);
}
