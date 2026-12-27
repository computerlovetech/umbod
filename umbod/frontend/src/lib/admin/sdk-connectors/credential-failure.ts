import { z } from 'zod';
import { AuthenticationRequiredError, HttpError, SchemaValidationError } from '../infrastructure/transport.js';
import { checkUnavailableSchema } from '../configuration-contract.js';
import { sdkRuntimeEligibilityErrorSchema } from './domain/schemas.js';
import { sdkRevisionConflictSchema } from './domain/revision.js';

const configurationConflict = z.object({ detail: z.object({ code: z.literal('configuration_changed') }) });
export const configurationRejectedSchema = z.object({ detail: z.object({ code: z.literal('configuration_invalid') }) });
export const fieldRejectionSchema = z.object({ detail: z.object({
  code: z.enum(['required_field', 'invalid_type', 'invalid_length', 'invalid_choice', 'invalid_value']),
  field: z.string().min(1)
}) });
export const bindingUnavailableSchema = z.union([
  checkUnavailableSchema, z.object({ detail: z.object({ code: z.literal('sdk_bindings_unavailable') }) })
]);
const credentialConflict = z.union([sdkRevisionConflictSchema, configurationConflict, sdkRuntimeEligibilityErrorSchema]);
const safeFailures = new Map<number, z.ZodType>([
  [409, credentialConflict], [422, configurationRejectedSchema.or(fieldRejectionSchema)], [503, bindingUnavailableSchema]
]);

export function isConfigurationConflict(error: unknown): boolean {
  return error instanceof HttpError && error.status === 409 && configurationConflict.safeParse(error.body).success;
}

export function credentialFailure(error: unknown): never {
  if (error instanceof AuthenticationRequiredError) throw error;
  if (error instanceof HttpError) {
    const safe = safeFailures.get(error.status)?.safeParse(error.body).data;
    throw new HttpError(error.status, '', safe);
  }
  if (error instanceof SchemaValidationError) throw new SchemaValidationError(error.direction, []);
  if (error instanceof DOMException && error.name === 'AbortError') throw new DOMException('Aborted', 'AbortError');
  throw new Error('Credential request failed');
}
