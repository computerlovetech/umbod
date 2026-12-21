import { HttpTransport } from '#lib/admin/infrastructure/http-transport.js';
import { BrowserDecisionMarkers } from '../standalone-setup/decision-markers.js';
import { PersonalReviewApi } from './infrastructure/client.js';
import { PersonalReviewState } from './review-state.svelte.js';

export type { PersonalReviewState };

export function createPersonalReviewState(): PersonalReviewState {
  return new PersonalReviewState(new PersonalReviewApi(new HttpTransport({})), new BrowserDecisionMarkers());
}
