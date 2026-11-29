import type { ConnectorConfigurationCheckResult } from '../connectors.js';
import type { InvocationPolicyMode } from '../invocation-policy.js';
import type { PortableConnectorConfiguration, PortableConnectorList, PortableConnectorRuntime, PortableConnectorTools, PortableConfigurationInput } from './domain/schemas.js';

export interface PortableConnectors {
  list(): Promise<PortableConnectorList>;
  getRuntime(id: string, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  setPublication(id: string, published: boolean, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  setToolActivation(id: string, operationName: string, enabled: boolean, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  setToolPolicy(id: string, operationName: string, mode: InvocationPolicyMode, expectedRevision: number, signal: AbortSignal): Promise<PortableConnectorRuntime>;
  getTools(id: string, signal: AbortSignal): Promise<PortableConnectorTools>;
  getConfiguration(id: string, signal: AbortSignal): Promise<PortableConnectorConfiguration>;
  checkConfiguration(id: string, body: PortableConfigurationInput, signal: AbortSignal): Promise<ConnectorConfigurationCheckResult>;
  replaceConfiguration(id: string, body: PortableConfigurationInput, signal: AbortSignal): Promise<PortableConnectorConfiguration>;
}
