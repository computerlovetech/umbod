import type { z } from 'zod';
import { defaultMappings } from '#lib/admin/system-settings/domain/provider-group-mappings.js';
import { HttpError, SchemaValidationError, type Transport, type TransportRequest } from '#lib/admin/infrastructure/http-transport.js';
import { boundReview, conflictSchema, decisionSchema, prepareSchema, prepareActionSchema, prepareResetSchema, type PreparationResult, preparedReview, inspectionSchema, referenceSchema, type Inspection, type Preparation, type Decision, type Reference, type Review, type WorkspaceReviews } from '../domain/review.js';

export const reviewPaths = {
  delete_connector: '/admin/connector-deletion-reviews',
  action: '/admin/action-reviews'
};

export class ReviewRequestError extends Error {
  constructor(readonly code?: z.infer<typeof conflictSchema>['detail']['code']) {
    super('Review request failed');
  }
}

function reviewPath(reference: Inspection, schema: typeof inspectionSchema | typeof referenceSchema): string {
  const validated = schema.safeParse(reference);
  if (!validated.success) throw new SchemaValidationError('outbound', validated.error.issues);
  return `${validated.data.operation === 'delete_connector' ? reviewPaths.delete_connector : reviewPaths.action}/${validated.data.interactionId}`;
}

export class ReviewApi implements WorkspaceReviews {
  constructor(private readonly transport: Transport) {}

  prepare(target: Preparation, signal: AbortSignal): Promise<PreparationResult> {
    if ('mappings' in target) {
      return this.request(signal, {
        method: 'POST', path: reviewPaths.action,
        requestBody: {
          kind: 'json', schema: prepareResetSchema,
          value: { operation: 'reset_provider_group_mappings', expected_revision: target.revision }
        },
        outputSchema: preparedReview(target).or(defaultMappings)
      });
    }
    const action = 'operation' in target;
    return this.request(signal, {
      method: 'POST', path: action ? reviewPaths.action : reviewPaths.delete_connector,
      requestBody: { kind: 'json', value: target, schema: action ? prepareActionSchema : prepareSchema },
      outputSchema: preparedReview(target)
    });
  }

  async inspect(reference: Inspection, signal: AbortSignal): Promise<Review> {
    return this.request(signal, {
      method: 'GET', path: reviewPath(reference, inspectionSchema), outputSchema: boundReview(reference)
    });
  }

  async decide(reference: Reference, decision: Decision, signal: AbortSignal): Promise<Review> {
    return this.request(signal, {
      method: 'POST', path: `${reviewPath(reference, referenceSchema)}/decision`,
      requestBody: { kind: 'json', value: { decision }, schema: decisionSchema }, outputSchema: boundReview(reference)
    });
  }

  private async request<T>(signal: AbortSignal, options: TransportRequest<T>): Promise<T> {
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
