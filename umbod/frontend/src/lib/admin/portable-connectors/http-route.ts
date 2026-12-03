import { connectorConfigurationCheckResultSchema, connectorPublicationResponseSchema, type ConnectorConfigurationCheckResult } from '../connectors.js';
import { SchemaValidationError, type Transport } from '../infrastructure/transport.js';
import {
  portableHttpAuthenticationSchema, portableHttpAuthenticationRemoveSchema, portableHttpAuthenticationUpdateSchema,
  type PortableHttpAuthentication, type PortableHttpAuthenticationUpdate
} from './domain/http-authentication.js';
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
  type PortableToolActivationBatchRequest,
  type PortableToolActivationBatchResponse
} from './domain/schemas.js';
import {
  portableActiveRevisionSchema, portableRevisionPairSchema, portableRevisionReceiptSchema,
  portableRevisionReportSchema, portableRevisionStatusSchema,
  type PortableActiveRevision, type PortableRevisionPair, type PortableRevisionReceipt,
  type PortableRevisionReport, type PortableRevisionStatus
} from './domain/revision.js';
import type { PortableConnectors } from './port.js';

const path = '/admin/connectors/portable';

function connectorPath(id: string): string {
  return `${path}/${encodeURIComponent(id)}`;
}

function httpAuthenticationPath(id: string, targetId: string): string {
  return `${connectorPath(id)}/http-authentication/${encodeURIComponent(targetId)}`;
}

export class PortableConnectorsRoute implements PortableConnectors {
  constructor(private readonly transport: Transport) {}

  list(signal?: AbortSignal): Promise<PortableConnectorList> {
    return this.transport.request({ method: 'GET', path, signal, outputSchema: portableConnectorListSchema });
  }

  delete(id: string, signal: AbortSignal): Promise<void> {
    return this.transport.request({ method: 'DELETE', path: connectorPath(id), signal, expectedStatus: 204 });
  }

  getHttpAuthentication(id: string, signal: AbortSignal): Promise<PortableHttpAuthentication> {
    return this.transport.request({
      method: 'GET', path: `${connectorPath(id)}/http-authentication`, signal, outputSchema: portableHttpAuthenticationSchema
    });
  }

  saveHttpAuthentication(id: string, targetId: string, value: PortableHttpAuthenticationUpdate, signal: AbortSignal): Promise<void> {
    return this.transport.request({
      method: 'PUT', path: httpAuthenticationPath(id, targetId), signal, expectedStatus: 204,
      requestBody: { kind: 'json', value, schema: portableHttpAuthenticationUpdateSchema }
    });
  }

  async removeHttpAuthentication(id: string, targetId: string, expectedActiveRevisionId: string, signal: AbortSignal): Promise<void> {
    const query = portableHttpAuthenticationRemoveSchema.safeParse({ expected_active_revision_id: expectedActiveRevisionId });
    if (!query.success) throw new SchemaValidationError('outbound', query.error.issues);
    return this.transport.request({
      method: 'DELETE', path: `${httpAuthenticationPath(id, targetId)}?${new URLSearchParams(query.data)}`, signal, expectedStatus: 204
    });
  }

  getActiveRevision(id: string, signal: AbortSignal): Promise<PortableActiveRevision> {
    return this.transport.request({
      method: 'GET', path: `${connectorPath(id)}/revision`, signal, outputSchema: portableActiveRevisionSchema
    });
  }

  getRevisionStatus(id: string, signal: AbortSignal): Promise<PortableRevisionStatus> {
    return this.transport.request({
      method: 'GET', path: `${connectorPath(id)}/revision/status`, signal, outputSchema: portableRevisionStatusSchema
    });
  }

  inspectRevision(id: string, value: PortableRevisionPair, signal: AbortSignal): Promise<PortableRevisionReport> {
    return this.transport.request({
      method: 'POST', path: `${connectorPath(id)}/revision/inspect`, signal,
      requestBody: { kind: 'json', value, schema: portableRevisionPairSchema },
      outputSchema: portableRevisionReportSchema
    });
  }

  applyRevision(id: string, value: PortableRevisionPair, signal: AbortSignal): Promise<PortableRevisionReceipt> {
    return this.transport.request({
      method: 'POST', path: `${connectorPath(id)}/revision/apply`, signal,
      requestBody: { kind: 'json', value, schema: portableRevisionPairSchema },
      outputSchema: portableRevisionReceiptSchema
    });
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

  saveToolSettings(id: string, value: PortableToolActivationBatchRequest, signal: AbortSignal): Promise<PortableToolActivationBatchResponse> {
    return this.transport.request({
      method: 'PUT',
      path: `${connectorPath(id)}/tools/activation`,
      signal,
      requestBody: { kind: 'json', value, schema: portableToolActivationBatchRequestSchema },
      outputSchema: portableToolActivationBatchResponseSchema
    });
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
