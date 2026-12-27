import type { SdkSetupApproval, SdkSetupApprovalField, SdkSetupReview } from './domain/sdk-setup.js';

export type SdkSetupResult =
  | { kind: 'review'; review: SdkSetupReview }
  | { kind: 'unavailable' | 'unknown' | 'check_unavailable' }
  | { kind: 'invalid'; fields: readonly SdkSetupApprovalField[] };

export interface SdkSetup {
  get(id: string, signal: AbortSignal): Promise<SdkSetupResult>;
  approve(id: string, approval: SdkSetupApproval, signal: AbortSignal): Promise<SdkSetupResult>;
  publish(setupId: string, connectorId: string, activeRevisionId: string, signal: AbortSignal): Promise<'published' | 'rejected' | 'unknown'>;
  cancel(id: string, signal: AbortSignal): Promise<SdkSetupResult>;
}
