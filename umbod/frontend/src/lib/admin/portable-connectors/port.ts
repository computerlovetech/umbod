import type { ConnectorConfigurationCheckResult } from '../connectors.js';
import type { PortableConnectorConfiguration, PortableConnectorList, PortableConnectorRuntime, PortableConnectorTools, PortableConfigurationInput, PortableToolActivationBatchRequest, PortableToolActivationBatchResponse } from './domain/schemas.js';

import type { PortableActiveRevision, PortableRevisionApply, PortableRevisionPair, PortableRevisionReceipt, PortableRevisionReport, PortableRevisionStatus } from './domain/revision.js';

import type { PortableHttpAuthentication, PortableHttpAuthenticationUpdate } from './domain/http-authentication.js';

export interface PortableConnectors {
  getHttpAuthentication(id: string, signal: AbortSignal): Promise<PortableHttpAuthentication>;
  saveHttpAuthentication(id: string, targetId: string, value: PortableHttpAuthenticationUpdate, signal: AbortSignal): Promise<void>;
  removeHttpAuthentication(id: string, targetId: string, expectedActiveRevisionId: string, signal: AbortSignal): Promise<void>;
  list(signal?: AbortSignal): Promise<PortableConnectorList>;
  delete(id: string, signal: AbortSignal): Promise<void>;
  getActiveRevision(id: string, signal: AbortSignal): Promise<PortableActiveRevision>;
  getRevisionStatus(id: string, signal: AbortSignal): Promise<PortableRevisionStatus>;
  inspectRevision(id: string, pair: PortableRevisionPair, signal: AbortSignal): Promise<PortableRevisionReport>;
  applyRevision(id: string, value: PortableRevisionApply, signal: AbortSignal): Promise<PortableRevisionReceipt>;
  getRuntime(id: string, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  setPublication(id: string, published: boolean, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  saveToolSettings(id: string, changes: PortableToolActivationBatchRequest, signal: AbortSignal): Promise<PortableToolActivationBatchResponse>;
  getTools(id: string, signal: AbortSignal): Promise<PortableConnectorTools>;
  getConfiguration(id: string, signal: AbortSignal): Promise<PortableConnectorConfiguration>;
  checkConfiguration(id: string, body: PortableConfigurationInput, signal: AbortSignal): Promise<ConnectorConfigurationCheckResult>;
  replaceConfiguration(id: string, body: PortableConfigurationInput, signal: AbortSignal): Promise<PortableConnectorConfiguration>;
}
