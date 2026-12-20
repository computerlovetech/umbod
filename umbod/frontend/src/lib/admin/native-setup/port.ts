import type { NativeApproval, NativeReview } from './domain.js';

export type NativeResult =
  | { kind: 'review'; review: NativeReview }
  | { kind: 'unavailable' | 'unknown' | 'invalid' | 'fresh_credentials_required' | 'check_unavailable' };

export interface NativeSetup {
  get(id: string, signal: AbortSignal): Promise<NativeResult>;
  approve(id: string, approval: NativeApproval, signal: AbortSignal): Promise<NativeResult>;
  cancel(id: string, signal: AbortSignal): Promise<NativeResult>;
}
