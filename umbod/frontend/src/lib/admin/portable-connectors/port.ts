import type { ConnectorConfigurationCheckResult } from '../connectors.js';
import type { PortableConnectorConfiguration, PortableConnectorList, PortableConnectorRuntime, PortableConnectorTools, PortableConfigurationInput, PortableToolActivationBatchRequest, PortableToolActivationBatchResponse } from './domain/schemas.js';

export interface PortableConnectors {
  list(): Promise<PortableConnectorList>;
  getRuntime(id: string, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  setPublication(id: string, published: boolean, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  saveToolSettings(id: string, changes: PortableToolActivationBatchRequest, signal: AbortSignal): Promise<PortableToolActivationBatchResponse>;
  getTools(id: string, signal: AbortSignal): Promise<PortableConnectorTools>;
  getConfiguration(id: string, signal: AbortSignal): Promise<PortableConnectorConfiguration>;
  checkConfiguration(id: string, body: PortableConfigurationInput, signal: AbortSignal): Promise<ConnectorConfigurationCheckResult>;
  replaceConfiguration(id: string, body: PortableConfigurationInput, signal: AbortSignal): Promise<PortableConnectorConfiguration>;
}
