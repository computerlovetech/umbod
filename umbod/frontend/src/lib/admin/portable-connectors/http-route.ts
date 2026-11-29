import { connectorConfigurationCheckResultSchema, connectorPublicationResponseSchema, type ConnectorConfigurationCheckResult } from '../connectors.js';
import type { Transport } from '../infrastructure/transport.js';
import type { InvocationPolicyMode } from '../invocation-policy.js';
import {
  portableConnectorConfigurationSchema,
  portableConnectorListSchema,
  portableConnectorRuntimeSchema,
  portableConnectorToolsSchema,
  portableToolActivationBatchRequestSchema,
  portableToolActivationBatchResponseSchema,
  portableConfigurationInputSchema,
  type PortableConnectorConfiguration,
  type PortableConnectorList,
  type PortableConnectorRuntime,
  type PortableConnectorTools,
  type PortableConfigurationInput,
  type PortableToolActivationBatchRequest
} from './domain/schemas.js';
import type { PortableConnectors } from './port.js';

const path = '/admin/connectors/portable';

function connectorPath(id: string): string {
  return `${path}/${encodeURIComponent(id)}`;
}

export class PortableConnectorsRoute implements PortableConnectors {
  constructor(private readonly transport: Transport) {}

  list(): Promise<PortableConnectorList> {
    return this.transport.request({ method: 'GET', path, outputSchema: portableConnectorListSchema });
  }

  getRuntime(id: string, signal: AbortSignal): Promise<PortableConnectorRuntime> {
    return this.transport.request({ method: 'GET', path: `${connectorPath(id)}/runtime`, signal, outputSchema: portableConnectorRuntimeSchema });
  }

  async setPublication(id: string, published: boolean, signal: AbortSignal): Promise<PortableConnectorRuntime> {
    await this.transport.request({
      method: published ? 'PUT' : 'DELETE',
      path: `${connectorPath(id)}/publication`,
      signal,
      outputSchema: connectorPublicationResponseSchema
    });
    return this.getRuntime(id, signal);
  }

  setToolActivation(id: string, operationName: string, enabled: boolean, signal: AbortSignal): Promise<PortableConnectorRuntime> {
    return this.#saveToolActivation(id, { tools: [{ tool_id: operationName, activation_status: enabled ? 'enabled' : 'disabled' }] }, signal);
  }

  setToolPolicy(id: string, operationName: string, mode: InvocationPolicyMode, expectedRevision: number, signal: AbortSignal): Promise<PortableConnectorRuntime> {
    return this.#saveToolActivation(id, { tools: [{ tool_id: operationName, invocation_mode: mode, expected_policy_revision: expectedRevision }] }, signal);
  }

  async #saveToolActivation(id: string, value: PortableToolActivationBatchRequest, signal: AbortSignal): Promise<PortableConnectorRuntime> {
    await this.transport.request({
      method: 'PUT',
      path: `${connectorPath(id)}/tools/activation`,
      signal,
      requestBody: { kind: 'json', value, schema: portableToolActivationBatchRequestSchema },
      outputSchema: portableToolActivationBatchResponseSchema
    });
    return this.getRuntime(id, signal);
  }

  getTools(id: string, signal: AbortSignal): Promise<PortableConnectorTools> {
    return this.transport.request({ method: 'GET', path: `${connectorPath(id)}/tools`, signal, outputSchema: portableConnectorToolsSchema });
  }

  getConfiguration(id: string, signal: AbortSignal): Promise<PortableConnectorConfiguration> {
    return this.transport.request({ method: 'GET', path: `${connectorPath(id)}/configuration`, signal, outputSchema: portableConnectorConfigurationSchema });
  }

  checkConfiguration(id: string, value: PortableConfigurationInput, signal: AbortSignal): Promise<ConnectorConfigurationCheckResult> {
    return this.transport.request({
      method: 'POST',
      path: `${connectorPath(id)}/configuration/validations`,
      signal,
      requestBody: { kind: 'json', value, schema: portableConfigurationInputSchema },
      outputSchema: connectorConfigurationCheckResultSchema
    });
  }

  replaceConfiguration(id: string, value: PortableConfigurationInput, signal: AbortSignal): Promise<PortableConnectorConfiguration> {
    return this.transport.request({
      method: 'PUT',
      path: `${connectorPath(id)}/configuration`,
      signal,
      requestBody: { kind: 'json', value, schema: portableConfigurationInputSchema },
      outputSchema: portableConnectorConfigurationSchema
    });
  }
}
