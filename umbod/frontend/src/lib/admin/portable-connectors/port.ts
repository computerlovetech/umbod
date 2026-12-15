import type { ConnectorPublication } from '../connector-publication';
import type { ConnectorConfiguration } from '../connector-configuration';
import type { Capabilities, CapabilityPatch } from '../capability-contract';
import type { PortableConnectorSummary, PortableConnectorRuntime } from './domain/schemas.js';

import type { PortableActiveRevision, PortableRevisionApply, PortableRevisionPair, PortableRevisionReceipt, PortableRevisionReport, PortableRevisionStatus } from './domain/revision.js';

import type { PortableHttpAuthentication, PortableHttpAuthenticationUpdate } from './domain/http-authentication.js';

export interface PortableCapabilities {
  get(kind: 'portable', id: string, include: readonly ['tools'], signal: AbortSignal): Promise<Capabilities<'tools'>>;
  patch(kind: 'portable', id: string, body: CapabilityPatch, include: readonly ['tools'], signal: AbortSignal): Promise<Capabilities<'tools'>>;
}

export interface PortableConnectors {
  readonly publication: ConnectorPublication;
  readonly capabilities: PortableCapabilities;
  getHttpAuthentication(id: string, signal: AbortSignal): Promise<PortableHttpAuthentication>;
  saveHttpAuthentication(id: string, targetId: string, value: PortableHttpAuthenticationUpdate, signal: AbortSignal): Promise<void>;
  removeHttpAuthentication(id: string, targetId: string, expectedActiveRevisionId: string, signal: AbortSignal): Promise<void>;
  readonly inventory: { get(kind: 'portable', id: string, signal: AbortSignal): Promise<PortableConnectorSummary> };
  delete(id: string, signal: AbortSignal): Promise<void>;
  getActiveRevision(id: string, signal: AbortSignal): Promise<PortableActiveRevision>;
  getRevisionStatus(id: string, signal: AbortSignal): Promise<PortableRevisionStatus>;
  inspectRevision(id: string, pair: PortableRevisionPair, signal: AbortSignal): Promise<PortableRevisionReport>;
  applyRevision(id: string, value: PortableRevisionApply, signal: AbortSignal): Promise<PortableRevisionReceipt>;
  getRuntime(id: string, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  readonly configuration: ConnectorConfiguration['portable'];
}
