import type { ConnectorPublication } from '../connector-publication';
import type { ConnectorConfiguration } from '../connector-configuration';
import type { Capabilities, CapabilityPatch } from '../capability-contract';
import type { BindingBatchReview } from '#lib/components/deletion-review/domain/binding-batch.js';
import type { SdkConfigurationChanges, SdkConnectorSummary, SdkConnectorRuntime } from './domain/schemas.js';

import type { SdkActiveRevision, SdkRevisionApply, SdkRevisionPair, SdkRevisionReceipt, SdkRevisionReport, SdkRevisionStatus } from './domain/revision.js';


export const sdkSections = ['tools', 'prompts', 'resources'] as const;
export type SdkInventory = Capabilities<typeof sdkSections[number]>;

export interface SdkCapabilities {
  get(kind: 'sdk', id: string, include: typeof sdkSections, signal: AbortSignal): Promise<SdkInventory>;
  patch(kind: 'sdk', id: string, body: CapabilityPatch, include: typeof sdkSections, signal: AbortSignal): Promise<SdkInventory>;
}

export interface BindingReviews {
  prepare(id: string, changes: SdkConfigurationChanges, signal: AbortSignal): Promise<BindingBatchReview>;
  inspect(interaction: string, signal: AbortSignal): Promise<BindingBatchReview>;
  decide(review: BindingBatchReview, changes: SdkConfigurationChanges | 'cancel', signal: AbortSignal): Promise<BindingBatchReview>;
}

export interface SdkConnectors {
  readonly bindingReviews: BindingReviews;
  readonly publication: ConnectorPublication;
  readonly capabilities: SdkCapabilities;
  readonly inventory: { get(kind: 'sdk', id: string, signal: AbortSignal): Promise<SdkConnectorSummary> };
  getActiveRevision(id: string, signal: AbortSignal): Promise<SdkActiveRevision>;
  getRevisionStatus(id: string, signal: AbortSignal): Promise<SdkRevisionStatus>;
  inspectRevision(id: string, pair: SdkRevisionPair, signal: AbortSignal): Promise<SdkRevisionReport>;
  applyRevision(id: string, value: SdkRevisionApply, signal: AbortSignal): Promise<SdkRevisionReceipt>;
  getRuntime(id: string, signal: AbortSignal): Promise<SdkConnectorRuntime>;
  readonly configuration: ConnectorConfiguration['sdk'];
}
