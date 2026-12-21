import { z } from 'zod';
import { connectorProposalPath } from '#lib/admin/infrastructure/connector-proposal-path.js';
import { HttpError, SchemaValidationError, type Transport } from '#lib/admin/infrastructure/http-transport.js';
import { PersonalServersRoute } from '#lib/admin/personal-mcp-servers/http-route.js';
import { PersonalServerDiscoveryRoute } from '#lib/admin/personal-mcp-servers/discovery-route.js';
import { saveResultSchema } from '#lib/admin/personal-mcp-servers/domain/setup.js';
import { approvalSchema, boundReview, type PersonalReviews, type Reference, type Review, type Save, type SaveInput } from '../domain/review.js';

function bounded(signal: AbortSignal): AbortSignal {
  return AbortSignal.any([signal, AbortSignal.timeout(90_000)]);
}

const conflict = z.strictObject({ detail: z.strictObject({ code: z.literal('connector_conflict') }) });
const rejection = z.strictObject({
  detail: z.strictObject({ code: z.enum(['invalid_personal_oauth_configuration', 'personal_oauth_encryption_required']) })
});

export class PersonalReviewApi implements PersonalReviews {
  readonly discovery: PersonalServerDiscoveryRoute;

  constructor(private readonly transport: Transport) {
    this.discovery = new PersonalServerDiscoveryRoute({
      request: (options) => transport.request({ ...options, privateSameOrigin: true, expectedStatus: 200, signal: AbortSignal.timeout(65_000) })
    });
  }

  inspect(reference: Reference, signal: AbortSignal): Promise<Review> {
    return this.transport.request({
      method: 'GET', path: connectorProposalPath(reference.setupId), privateSameOrigin: true, signal: bounded(signal),
      expectedStatus: 200, outputSchema: boundReview(reference)
    });
  }

  cancel(reference: Reference, signal: AbortSignal): Promise<Review> {
    return this.transport.request({
      method: 'POST', path: connectorProposalPath(reference.setupId, '/cancel'), privateSameOrigin: true, signal: bounded(signal),
      expectedStatus: 200, outputSchema: boundReview(reference).refine((value) => value.status !== 'waiting_for_user')
    });
  }

  async save(reference: Reference, input: SaveInput, signal: AbortSignal): Promise<Save> {
    try {
      if ('confirm_replacement' in input) {
        return await this.transport.request({
          method: 'POST', path: connectorProposalPath(reference.setupId, '/approve'), privateSameOrigin: true,
          body: input, inputSchema: approvalSchema, outputSchema: saveResultSchema, expectedStatus: 200, signal: bounded(signal)
        });
      }
      const servers = new PersonalServersRoute({
        request: (options) => this.transport.request({ ...options, expectedStatus: 201, signal: bounded(signal) })
      });
      const saved = await servers.create(input, reference.setupId);
      if (saved.outcome !== 'refresh_required' && (
        saved.connector.public_path !== input.metadata.public_path ||
        saved.connector.endpoint_url !== input.configuration.endpoint_url
      )) throw new SchemaValidationError('inbound', []);
      return saved;
    } catch (error) {
      if (!(error instanceof HttpError)) throw error;
      if ('metadata' in input && error.status === 409 && conflict.safeParse(error.body).success) {
        return { outcome: 'rejected', message: 'Connector already exists. Check the name and dedicated MCP path.' };
      }
      if (error.status !== 422) throw error;
      const parsed = rejection.safeParse(error.body);
      if (!parsed.success) throw error;
      return {
        outcome: 'rejected',
        message: parsed.data.detail.code === 'personal_oauth_encryption_required'
          ? 'Confidential clients require encryption on this deployment.'
          : 'Check the server details and OAuth settings before confirming again.'
      };
    }
  }
}
