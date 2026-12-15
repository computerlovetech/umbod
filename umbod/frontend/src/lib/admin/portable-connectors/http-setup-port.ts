import type { HttpSetupApproval, HttpSetupApprovalField, HttpSetupReview } from './domain/http-setup.js';

export type HttpSetupResult =
  | { kind: 'review'; review: HttpSetupReview }
  | { kind: 'unavailable' | 'unknown' }
  | { kind: 'invalid'; fields: readonly HttpSetupApprovalField[] };

export interface HttpSetup {
  get(id: string, signal: AbortSignal): Promise<HttpSetupResult>;
  approve(id: string, approval: HttpSetupApproval, signal: AbortSignal): Promise<HttpSetupResult>;
  publish(setupId: string, connectorId: string, activeRevisionId: string, signal: AbortSignal): Promise<'published' | 'rejected' | 'unknown'>;
  cancel(id: string, signal: AbortSignal): Promise<HttpSetupResult>;
}
