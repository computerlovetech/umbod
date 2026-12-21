import type { z } from 'zod';
import { HttpError, SchemaValidationError, type Transport, type TransportRequest } from '#lib/admin/infrastructure/http-transport.js';
import { boundReview, conflictSchema, decisionSchema, prepareSchema, preparedReview, referenceSchema, type Connector, type Decision, type Reference, type Review, type WorkspaceReviews } from '../domain/review.js';

const root = '/admin/connector-deletion-reviews';

export class ReviewRequestError extends Error {
  constructor(readonly code?: z.infer<typeof conflictSchema>['detail']['code']) {
    super('Review request failed');
  }
}

function reviewPath(reference: Reference): string {
  const validated = referenceSchema.safeParse(reference);
  if (!validated.success) throw new SchemaValidationError('outbound', validated.error.issues);
  return `${root}/${validated.data.interactionId}`;
}

export class ReviewApi implements WorkspaceReviews {
  constructor(private readonly transport: Transport) {}

  prepare(target: Connector, signal: AbortSignal): Promise<Review> {
    return this.request(signal, {
      method: 'POST', path: root, requestBody: { kind: 'json', value: target, schema: prepareSchema },
      outputSchema: preparedReview(target)
    });
  }

  async inspect(reference: Reference, signal: AbortSignal): Promise<Review> {
    return this.request(signal, {
      method: 'GET', path: reviewPath(reference), outputSchema: boundReview(reference)
    });
  }

  async decide(reference: Reference, decision: Decision, signal: AbortSignal): Promise<Review> {
    return this.request(signal, {
      method: 'POST', path: `${reviewPath(reference)}/decision`,
      requestBody: { kind: 'json', value: { decision }, schema: decisionSchema }, outputSchema: boundReview(reference)
    });
  }

  private async request(signal: AbortSignal, options: TransportRequest<Review>): Promise<Review> {
    try {
      return await this.transport.request({
        ...options, privateSameOrigin: true, expectedStatus: 200,
        signal: AbortSignal.any([signal, AbortSignal.timeout(30_000)])
      });
    } catch (error) {
      if (error instanceof SchemaValidationError) throw error;
      const conflict = error instanceof HttpError && error.status === 409
        ? conflictSchema.safeParse(error.body).data : undefined;
      throw new ReviewRequestError(conflict?.detail.code);
    }
  }
}
