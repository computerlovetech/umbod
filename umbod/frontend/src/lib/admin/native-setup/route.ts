import { approvalUnavailableSchema, freshCredentialsRequiredSchema } from '../configuration-contract.js';
import { connectorProposalPath, type ProposalAction } from '../infrastructure/connector-proposal-path.js';
import { AuthenticationRequiredError, HttpError, type Transport, type TransportRequest } from '../infrastructure/transport.js';
import { approvalSchema, freshCredentialsSchema, nativeReviewSchema, nativeSetupId, type NativeApproval, type NativeReview } from './domain.js';
import type { NativeResult, NativeSetup } from './port.js';

function failure(error: unknown): NativeResult {
  if (error instanceof AuthenticationRequiredError) return { kind: 'unavailable' };
  if (!(error instanceof HttpError)) return { kind: 'unknown' };
  if ([401, 403, 404].includes(error.status)) return { kind: 'unavailable' };
  if (error.status === 503 && approvalUnavailableSchema.safeParse(error.body).success) return { kind: 'check_unavailable' };
  if (error.status !== 422) return { kind: 'unknown' };
  return { kind: freshCredentialsSchema.safeParse(error.body).success || freshCredentialsRequiredSchema.safeParse(error.body).success ? 'fresh_credentials_required' : 'invalid' };
}

export class NativeSetupRoute implements NativeSetup {
  constructor(private readonly transport: Transport) {}

  get(id: string, signal: AbortSignal): Promise<NativeResult> {
    return this.#request(id, '', { method: 'GET', signal });
  }

  approve(id: string, value: NativeApproval, signal: AbortSignal): Promise<NativeResult> {
    return this.#request(id, '/approve', {
      method: 'POST', signal, requestBody: { kind: 'json', value, schema: approvalSchema }
    });
  }

  cancel(id: string, signal: AbortSignal): Promise<NativeResult> {
    return this.#request(id, '/cancel', { method: 'POST', signal });
  }

  async #request(id: string, action: ProposalAction, request: Omit<TransportRequest<NativeReview>, 'path'>): Promise<NativeResult> {
    if (!nativeSetupId.safeParse(id).success) return { kind: 'unavailable' };
    try {
      const review = await this.transport.request({
        ...request, path: connectorProposalPath(id, action), outputSchema: nativeReviewSchema, privateSameOrigin: true
      });
      if (review.status === 'waiting_for_user' && review.setup_id.toLowerCase() !== id.toLowerCase()) return { kind: 'unavailable' };
      return { kind: 'review', review };
    } catch (error) {
      return failure(error);
    }
  }
}
