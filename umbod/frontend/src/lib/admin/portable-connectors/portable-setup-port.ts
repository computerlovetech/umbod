import type { PortableSetupApproval, PortableSetupApprovalField, PortableSetupReview } from './domain/portable-setup.js';

export type PortableSetupResult =
  | { kind: 'review'; review: PortableSetupReview }
  | { kind: 'unavailable' | 'unknown' | 'check_unavailable' }
  | { kind: 'invalid'; fields: readonly PortableSetupApprovalField[] };

export interface PortableSetup {
  get(id: string, signal: AbortSignal): Promise<PortableSetupResult>;
  approve(id: string, approval: PortableSetupApproval, signal: AbortSignal): Promise<PortableSetupResult>;
  publish(setupId: string, connectorId: string, activeRevisionId: string, signal: AbortSignal): Promise<'published' | 'rejected' | 'unknown'>;
  cancel(id: string, signal: AbortSignal): Promise<PortableSetupResult>;
}
