import type { ConnectorPublication } from '../connector-publication';
import type { ConnectorConfiguration } from '../connector-configuration';
import type { Capabilities, CapabilityPatch } from '../capability-contract';
import type { BindingBatchReview } from '#lib/components/deletion-review/domain/binding-batch.js';
import type { PortableConfigurationChanges, PortableConnectorSummary, PortableConnectorRuntime } from './domain/schemas.js';

import type { PortableActiveRevision, PortableRevisionApply, PortableRevisionPair, PortableRevisionReceipt, PortableRevisionReport, PortableRevisionStatus } from './domain/revision.js';


export interface PortableCapabilities {
  get(kind: 'portable', id: string, include: readonly ['tools'], signal: AbortSignal): Promise<Capabilities<'tools'>>;
  patch(kind: 'portable', id: string, body: CapabilityPatch, include: readonly ['tools'], signal: AbortSignal): Promise<Capabilities<'tools'>>;
}

export interface BindingReviews {
  prepare(id: string, changes: PortableConfigurationChanges, signal: AbortSignal): Promise<BindingBatchReview>;
  inspect(interaction: string, signal: AbortSignal): Promise<BindingBatchReview>;
  decide(review: BindingBatchReview, changes: PortableConfigurationChanges | 'cancel', signal: AbortSignal): Promise<BindingBatchReview>;
}

export interface PortableConnectors {
  readonly bindingReviews: BindingReviews;
  readonly publication: ConnectorPublication;
  readonly capabilities: PortableCapabilities;
  readonly inventory: { get(kind: 'portable', id: string, signal: AbortSignal): Promise<PortableConnectorSummary> };
  getActiveRevision(id: string, signal: AbortSignal): Promise<PortableActiveRevision>;
  getRevisionStatus(id: string, signal: AbortSignal): Promise<PortableRevisionStatus>;
  inspectRevision(id: string, pair: PortableRevisionPair, signal: AbortSignal): Promise<PortableRevisionReport>;
  applyRevision(id: string, value: PortableRevisionApply, signal: AbortSignal): Promise<PortableRevisionReceipt>;
  getRuntime(id: string, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  readonly configuration: ConnectorConfiguration['portable'];
}
