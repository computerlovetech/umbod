import { z } from 'zod';
import { AuthenticationRequiredError, HttpError, type Transport, type TransportRequest } from '../infrastructure/transport.js';
import { httpSetupApprovalSchema, httpSetupReviewSchema, type HttpSetupApproval, type HttpSetupReview } from './domain/http-setup.js';
import type { HttpSetup, HttpSetupResult } from './http-setup-port.js';

const configurationFailure = z.object({ detail: z.object({ code: z.literal('configuration_check_failed') }) });

const validationDetails = z.object({
  detail: z.array(z.object({ loc: z.tuple([z.literal('body')]).rest(z.unknown()) }))
});

const approvalField = z.enum(['origin', 'authentication_type', 'bearer_token']);

function failure(error: unknown): HttpSetupResult {
  if (error instanceof AuthenticationRequiredError) return { kind: 'unavailable' };
  if (!(error instanceof HttpError)) return { kind: 'unknown' };
  if ([401, 403, 404].includes(error.status)) return { kind: 'unavailable' };
  if (error.status !== 422) return { kind: 'unknown' };
  if (configurationFailure.safeParse(error.body).success) return { kind: 'configuration_failed' };
  const details = validationDetails.safeParse(error.body);
  const fields = details.data?.detail.flatMap(({ loc }) => {
    const field = approvalField.safeParse(loc.at(-1));
    return field.success ? [field.data] : [];
  }) ?? [];
  return { kind: 'invalid', fields };
}

function setupPath(id: string): string {
  return `/admin/connectors/portable/http-setup/${encodeURIComponent(id)}`;
}

export class HttpSetupRoute implements HttpSetup {
  constructor(private readonly transport: Transport) {}

  get(id: string, signal: AbortSignal): Promise<HttpSetupResult> {
    return this.#request({ method: 'GET', path: setupPath(id), signal });
  }

  approve(id: string, value: HttpSetupApproval, signal: AbortSignal): Promise<HttpSetupResult> {
    return this.#request({
      method: 'POST', path: `${setupPath(id)}/approve`, signal,
      requestBody: { kind: 'json', value, schema: httpSetupApprovalSchema }
    });
  }

  cancel(id: string, signal: AbortSignal): Promise<HttpSetupResult> {
    return this.#request({ method: 'POST', path: `${setupPath(id)}/cancel`, signal });
  }

  async #request(request: TransportRequest<HttpSetupReview>): Promise<HttpSetupResult> {
    try {
      const review = await this.transport.request({ ...request, outputSchema: httpSetupReviewSchema, privateSameOrigin: true });
      return { kind: 'review', review };
    } catch (error) {
      return failure(error);
    }
  }
}
