import type { ConnectorConfigurationCheckResult } from '../connectors.js';
import type { PortableConnectorConfiguration, PortableConnectorList, PortableConnectorRuntime, PortableConnectorTools, PortableConfigurationInput, PortableToolActivationBatchRequest, PortableToolActivationBatchResponse } from './domain/schemas.js';

import type { PortableActiveRevision, PortableRevisionPair, PortableRevisionReceipt, PortableRevisionReport, PortableRevisionStatus } from './domain/revision.js';

export interface PortableConnectors {
  list(signal?: AbortSignal): Promise<PortableConnectorList>;
  delete(id: string, signal: AbortSignal): Promise<void>;
  getActiveRevision(id: string, signal: AbortSignal): Promise<PortableActiveRevision>;
  getRevisionStatus(id: string, signal: AbortSignal): Promise<PortableRevisionStatus>;
  inspectRevision(id: string, pair: PortableRevisionPair, signal: AbortSignal): Promise<PortableRevisionReport>;
  applyRevision(id: string, pair: PortableRevisionPair, signal: AbortSignal): Promise<PortableRevisionReceipt>;
  getRuntime(id: string, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  setPublication(id: string, published: boolean, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  saveToolSettings(id: string, changes: PortableToolActivationBatchRequest, signal: AbortSignal): Promise<PortableToolActivationBatchResponse>;
  getTools(id: string, signal: AbortSignal): Promise<PortableConnectorTools>;
  getConfiguration(id: string, signal: AbortSignal): Promise<PortableConnectorConfiguration>;
  checkConfiguration(id: string, body: PortableConfigurationInput, signal: AbortSignal): Promise<ConnectorConfigurationCheckResult>;
  replaceConfiguration(id: string, body: PortableConfigurationInput, signal: AbortSignal): Promise<PortableConnectorConfiguration>;
}
