import { z } from 'zod';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';

const syncError = z.object({
  detail: z.object({ code: z.enum([
    'source_not_found', 'stale_preview', 'candidate_not_pending', 'storage_unavailable',
    'source_unavailable', 'access_denied', 'unsupported_access', 'source_limit_exceeded',
    'ref_not_found', 'directory_not_found', 'invalid_skill', 'duplicate_skill_name',
    'upstream_rate_limited', 'upstream_timed_out', 'connection_not_configured', 'github_app_connection_not_found'
  ]) })
});

type SyncErrorCode = z.infer<typeof syncError>['detail']['code'];
export type SyncAccessLoss = 'signin' | 'forbidden';
export type SkillSourceSyncFailure = SyncErrorCode | SyncAccessLoss | 'unavailable';
export type InterpretSkillSourceSyncError = (error: unknown) => SkillSourceSyncFailure;

export function interpretSkillSourceSyncError(error: unknown): SkillSourceSyncFailure {
  if (error instanceof AuthenticationRequiredError) return 'signin';
  if (!(error instanceof HttpError)) return 'unavailable';
  if (error.status === 401) return 'signin';
  if (error.status === 403) return 'forbidden';
  return syncError.safeParse(error.body).data?.detail.code ?? (error.status === 404 ? 'source_not_found' : 'unavailable');
}
