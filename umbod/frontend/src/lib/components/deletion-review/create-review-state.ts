import type { Reviews } from './domain/review.js';
import { ReviewApi } from './infrastructure/client.js';
import { HttpTransport } from '#lib/admin/infrastructure/http-transport.js';
import { BrowserDecisionMarkers } from '../standalone-setup/decision-markers.js';
import { ReviewState, type PreparedReview } from './review-state.svelte.js';

export function createReviewApi(): ReviewApi {
  return new ReviewApi(new HttpTransport({}));
}

export function createReviewState(reviews: Reviews = createReviewApi(), prepared?: PreparedReview): ReviewState {
  return new ReviewState(reviews, new BrowserDecisionMarkers('umbod:deletion:pending:'), prepared);
}
