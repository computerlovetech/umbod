import { z } from 'zod';
import { AuthenticationRequiredError, HttpError, SchemaValidationError } from '../infrastructure/transport.js';
import { portableRevisionConflictSchema } from './domain/revision.js';

const configurationConflict = z.object({ detail: z.object({ code: z.literal('configuration_changed') }) });
const credentialConflict = z.union([portableRevisionConflictSchema, configurationConflict]);

export function isConfigurationConflict(error: unknown): boolean {
  return error instanceof HttpError && error.status === 409 && configurationConflict.safeParse(error.body).success;
}

export function credentialFailure(error: unknown): never {
  if (error instanceof AuthenticationRequiredError) throw error;
  if (error instanceof HttpError) {
    const safe = error.status === 409 ? credentialConflict.safeParse(error.body).data : undefined;
    throw new HttpError(error.status, '', safe);
  }
  if (error instanceof SchemaValidationError) throw new SchemaValidationError(error.direction, []);
  if (error instanceof DOMException && error.name === 'AbortError') throw new DOMException('Aborted', 'AbortError');
  throw new Error('Credential request failed');
}
