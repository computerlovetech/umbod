import { boundReview, decisionSchema, prepareSchema, preparedReview, referenceSchema, type Connector, type Decision, type Reference, type Review, type WorkspaceReviews } from '../domain/review.js';
import type { Transport } from './transport.js';
import { SchemaValidationError } from './private-transport.js';

const root = '/api/admin/connector-deletion-reviews';

function reviewPath(reference: Reference): string {
  const validated = referenceSchema.safeParse(reference);
  if (!validated.success) throw new SchemaValidationError('outbound', validated.error.issues);
  return `${root}/${validated.data.interactionId}`;
}

class DeletionReviews implements WorkspaceReviews {
  constructor(private readonly transport: Transport) {}

  async prepare(target: Connector, signal: AbortSignal): Promise<Review> {
    return this.transport.request({
      method: 'POST', path: root, body: target, inputSchema: prepareSchema,
      outputSchema: preparedReview(target), signal
    });
  }

  async inspect(reference: Reference, signal: AbortSignal): Promise<Review> {
    return this.transport.request({
      method: 'GET', path: reviewPath(reference), outputSchema: boundReview(reference), signal
    });
  }

  async decide(reference: Reference, decision: Decision, signal: AbortSignal): Promise<Review> {
    return this.transport.request({
      method: 'POST', path: `${reviewPath(reference)}/decision`, body: { decision },
      inputSchema: decisionSchema, outputSchema: boundReview(reference), signal
    });
  }
}

export class ReviewApi {
  readonly reviews: WorkspaceReviews;

  constructor(transport: Transport) {
    this.reviews = new DeletionReviews(transport);
  }
}
