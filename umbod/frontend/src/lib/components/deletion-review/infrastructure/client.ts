import type { z } from 'zod';
import { HttpError, SchemaValidationError, type Transport, type TransportRequest } from '#lib/admin/infrastructure/http-transport.js';
import { boundReview, conflictSchema, decisionSchema, prepareSchema, prepareGroupSchema, preparedReview, referenceSchema, type Preparation, type Decision, type Reference, type Review, type WorkspaceReviews } from '../domain/review.js';

export const reviewPaths = {
  delete_connector: '/admin/connector-deletion-reviews',
  delete_group: '/admin/action-reviews'
};

export class ReviewRequestError extends Error {
  constructor(readonly code?: z.infer<typeof conflictSchema>['detail']['code']) {
    super('Review request failed');
  }
}

function reviewPath(reference: Reference): string {
  const validated = referenceSchema.safeParse(reference);
  if (!validated.success) throw new SchemaValidationError('outbound', validated.error.issues);
  return `${reviewPaths[validated.data.operation]}/${validated.data.interactionId}`;
}

export class ReviewApi implements WorkspaceReviews {
  constructor(private readonly transport: Transport) {}

  prepare(target: Preparation, signal: AbortSignal): Promise<Review> {
    const group = 'operation' in target;
    return this.request(signal, {
      method: 'POST', path: group ? reviewPaths.delete_group : reviewPaths.delete_connector,
      requestBody: { kind: 'json', value: target, schema: group ? prepareGroupSchema : prepareSchema },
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
      const conflict = error instanceof HttpError && [404, 409, 503].includes(error.status)
        ? conflictSchema.safeParse(error.body).data : undefined;
      throw new ReviewRequestError(conflict?.detail.code);
    }
  }
}
