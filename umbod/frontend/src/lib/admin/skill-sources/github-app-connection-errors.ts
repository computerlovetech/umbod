import { z } from 'zod';
import { AuthenticationRequiredError, HttpError, SchemaValidationError } from '../infrastructure/transport.js';

const detailSchema = z.object({ detail: z.object({ code: z.string() }) });

const messages = {
  '404:github_app_connection_not_found': 'This GitHub App connection no longer exists.',
  '503:github_app_connection_storage_unavailable': 'GitHub App connection storage is unavailable. Try again later.',
  '422:validation_error': 'Check the connection fields and enter the private key again.',
  '422:connection_not_configured': 'This connection is not configured. Check the GitHub App settings and key.',
  '422:access_denied': 'GitHub denied access. Check the app, key, and installation access to this repository.',
  '502:source_unavailable': 'GitHub could not be reached. Try again.',
  '503:upstream_rate_limited': 'GitHub is rate limiting requests. Wait and try again.',
  '504:upstream_timed_out': 'GitHub took too long to respond. Try again.'
} as const;

export const unconfirmedConnectionChange = 'Could not confirm the change. Check the connection inventory before trying again.';

export function gitHubAppConnectionError(error: unknown): string {
  if (error instanceof AuthenticationRequiredError) return 'Sign in again to manage GitHub App connections.';
  if (error instanceof SchemaValidationError && error.direction === 'outbound') {
    return 'Check the connection fields and enter the private key again. IDs must be positive whole numbers no greater than 9007199254740991.';
  }
  if (error instanceof HttpError) {
    if (error.status === 403) return 'You do not have permission to manage GitHub App connections.';
    const code = detailSchema.safeParse(error.body).data?.detail.code;
    const key = `${error.status}:${code}`;
    if (Object.hasOwn(messages, key)) return messages[key as keyof typeof messages];
  }
  return unconfirmedConnectionChange;
}
