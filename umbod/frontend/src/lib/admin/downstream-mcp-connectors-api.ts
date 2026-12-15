import type { z } from 'zod';
import { SchemaValidationError, type Transport } from './infrastructure/transport';
import {
  downstreamMcpConnectorCreateInputSchema,
  downstreamMcpConnectorMetadataPatchSchema, downstreamMcpConnectorConfigurationInputSchema, downstreamMcpConnectorConfigurationSchema,
  downstreamMcpConnectorListSchema,
  downstreamMcpConnectorSchema,
  downstreamMcpPublicationSchema,
  type DownstreamMcpConnectorCreateInput,
  type DownstreamMcpConnectorMetadataPatch, type DownstreamMcpConnectorConfigurationInput
} from './downstream-mcp-connectors';

import { setupCreateOptions } from './mcp-setup-api.js';

export class DownstreamMcpConnectorsRoute {
  constructor(private readonly transport: Transport) {}

  async list(): Promise<z.infer<typeof downstreamMcpConnectorListSchema>> {
    const result = await this.transport.request({ method: 'GET', path: '/admin/connectors/mcp', outputSchema: downstreamMcpConnectorListSchema });
    return result;
  }

  get(connectorId: string): Promise<z.infer<typeof downstreamMcpConnectorSchema>> {
    return this.transport.request({ method: 'GET', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}`, outputSchema: downstreamMcpConnectorSchema });
  }

  async requireShared(connectorId: string): Promise<void> {
    const connector = await this.get(connectorId);
    if (connector.authorization_mode !== 'shared') throw new SchemaValidationError('inbound', []);
  }

  create(body: DownstreamMcpConnectorCreateInput, setupId?: string): Promise<z.infer<typeof downstreamMcpConnectorSchema>> {
    return this.transport.request({ method: 'POST', path: '/admin/connectors/mcp', ...setupCreateOptions(setupId), body, inputSchema: downstreamMcpConnectorCreateInputSchema, outputSchema: downstreamMcpConnectorSchema });
  }

  async patchMetadata(connectorId: string, body: DownstreamMcpConnectorMetadataPatch): Promise<z.infer<typeof downstreamMcpConnectorSchema>> {
    await this.requireShared(connectorId);
    return this.transport.request({ method: 'PATCH', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}`, body, inputSchema: downstreamMcpConnectorMetadataPatchSchema, outputSchema: downstreamMcpConnectorSchema });
  }

  async putConfiguration(connectorId: string, body: DownstreamMcpConnectorConfigurationInput): Promise<z.infer<typeof downstreamMcpConnectorConfigurationSchema>> {
    await this.requireShared(connectorId);
    return this.transport.request({ method: 'PUT', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}/configuration`, body, inputSchema: downstreamMcpConnectorConfigurationInputSchema, outputSchema: downstreamMcpConnectorConfigurationSchema });
  }

  async delete(connectorId: string): Promise<void> {
    await this.get(connectorId);
    return this.transport.request<void>({ method: 'DELETE', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}` });
  }

  async discover(connectorId: string): Promise<z.infer<typeof downstreamMcpConnectorSchema>> {
    await this.requireShared(connectorId);
    return this.transport.request({ method: 'POST', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}/discoveries`, outputSchema: downstreamMcpConnectorSchema });
  }

  async publish(connectorId: string): Promise<z.infer<typeof downstreamMcpPublicationSchema>> {
    await this.get(connectorId);
    return this.transport.request({ method: 'PUT', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}/publication`, outputSchema: downstreamMcpPublicationSchema });
  }

  async unpublish(connectorId: string): Promise<z.infer<typeof downstreamMcpPublicationSchema>> {
    await this.get(connectorId);
    return this.transport.request({ method: 'DELETE', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}/publication`, outputSchema: downstreamMcpPublicationSchema });
  }
}
