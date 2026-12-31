import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';

export function groupConflict(error: unknown): string | undefined {
  if (!(error instanceof HttpError) || error.status !== 409) return;
  const { body } = error;
  if (!body || typeof body !== 'object' || !('detail' in body)) return;
  const { detail } = body;
  if (detail && typeof detail === 'object' && 'code' in detail && typeof detail.code === 'string') return detail.code;
}

export function accessDenied(error: unknown): boolean {
  return error instanceof AuthenticationRequiredError || (error instanceof HttpError && [401, 403].includes(error.status));
}

export const changedGroup = 'Group identity changed. Reload the page and select the group again.';
