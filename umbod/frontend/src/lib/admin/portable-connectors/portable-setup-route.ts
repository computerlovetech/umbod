import { z } from 'zod';
import { approvalUnavailableSchema } from '../configuration-contract.js';
import { connectorProposalPath, type ProposalAction } from '../infrastructure/connector-proposal-path.js';
import { AuthenticationRequiredError, HttpError, SchemaValidationError, type Transport, type TransportRequest } from '../infrastructure/transport.js';
import { approvalLocationSchema, portableSetupApprovalSchema, portableSetupIdSchema, portableSetupReviewSchema, type PortableSetupApproval, type PortableSetupReview } from './domain/portable-setup.js';
import type { PortableSetup, PortableSetupResult } from './portable-setup-port.js';

const publicationSchema = z.strictObject({ connector_id: z.uuid(), active_revision_id: z.uuid() });

const validationDetails = z.object({
  detail: z.array(z.object({ loc: z.tuple([z.literal('body')]).rest(z.unknown()) }))
});

function failure(error: unknown): PortableSetupResult {
  if (error instanceof AuthenticationRequiredError) return { kind: 'unavailable' };
  if (!(error instanceof HttpError)) return { kind: 'unknown' };
  if ([401, 403, 404].includes(error.status)) return { kind: 'unavailable' };
  if (error.status === 503 && approvalUnavailableSchema.safeParse(error.body).success) return { kind: 'check_unavailable' };
  if (error.status !== 422) return { kind: 'unknown' };
  const details = validationDetails.safeParse(error.body);
  const fields = details.data?.detail.flatMap(({ loc }) => {
    const field = approvalLocationSchema.safeParse(loc);
    return field.success ? [field.data] : [];
  }) ?? [];
  return { kind: 'invalid', fields };
}

export class PortableSetupRoute implements PortableSetup {
  constructor(private readonly transport: Transport) {}

  get(id: string, signal: AbortSignal): Promise<PortableSetupResult> {
    return this.#request(id, '', { method: 'GET', signal });
  }

  approve(id: string, value: PortableSetupApproval, signal: AbortSignal): Promise<PortableSetupResult> {
    return this.#request(id, '/approve', {
      method: 'POST', signal,
      requestBody: { kind: 'json', value, schema: portableSetupApprovalSchema }
    });
  }

  async publish(setupId: string, connectorId: string, activeRevisionId: string, signal: AbortSignal): Promise<'published' | 'rejected' | 'unknown'> {
    if (!portableSetupIdSchema.safeParse(setupId).success) return 'rejected';
    try {
      await this.transport.request({
        method: 'POST', path: `/admin/connectors/portable/setup/${encodeURIComponent(setupId)}/publish`, signal, privateSameOrigin: true, expectedStatus: 204,
        requestBody: {
          kind: 'json', schema: publicationSchema,
          value: { connector_id: connectorId, active_revision_id: activeRevisionId }
        }
      });
      return 'published';
    } catch (error) {
      if (error instanceof SchemaValidationError && error.direction === 'outbound') return 'rejected';
      if (error instanceof AuthenticationRequiredError) return 'rejected';
      if (error instanceof HttpError && [401, 403, 404, 409, 422].includes(error.status)) return 'rejected';
      return 'unknown';
    }
  }

  cancel(id: string, signal: AbortSignal): Promise<PortableSetupResult> {
    return this.#request(id, '/cancel', { method: 'POST', signal });
  }

  async #request(id: string, action: ProposalAction, request: Omit<TransportRequest<PortableSetupReview>, 'path'>): Promise<PortableSetupResult> {
    if (!portableSetupIdSchema.safeParse(id).success) return { kind: 'unavailable' };
    try {
      const review = await this.transport.request({ ...request, path: connectorProposalPath(id, action), outputSchema: portableSetupReviewSchema, privateSameOrigin: true });
      return { kind: 'review', review };
    } catch (error) {
      return failure(error);
    }
  }
}
