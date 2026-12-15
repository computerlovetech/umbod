import type { ConnectorInventory } from './connector-inventory';
import type { z } from 'zod';
import { SchemaValidationError, type Transport } from './infrastructure/transport';
import {
  downstreamMcpConnectorCreateInputSchema,
  downstreamMcpConnectorMetadataPatchSchema,
  downstreamMcpConnectorSchema,
  type DownstreamMcpConnectorCreateInput,
  type DownstreamMcpConnectorMetadataPatch
} from './downstream-mcp-connectors';

import { setupCreateOptions } from './mcp-setup-api.js';

export class DownstreamMcpConnectorsRoute {
  constructor(private readonly transport: Transport, private readonly inventory: Pick<ConnectorInventory, 'get'>) {}

  async requireShared(connectorId: string): Promise<void> {
    const connector = await this.inventory.get('downstream_mcp', connectorId);
    if (connector.authorization_mode !== 'shared') throw new SchemaValidationError('inbound', []);
  }

  create(body: DownstreamMcpConnectorCreateInput, setupId?: string): Promise<z.infer<typeof downstreamMcpConnectorSchema>> {
    return this.transport.request({ method: 'POST', path: '/admin/connectors/mcp', ...setupCreateOptions(setupId), body, inputSchema: downstreamMcpConnectorCreateInputSchema, outputSchema: downstreamMcpConnectorSchema });
  }

  async patchMetadata(connectorId: string, body: DownstreamMcpConnectorMetadataPatch): Promise<z.infer<typeof downstreamMcpConnectorSchema>> {
    await this.requireShared(connectorId);
    return this.transport.request({ method: 'PATCH', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}`, body, inputSchema: downstreamMcpConnectorMetadataPatchSchema, outputSchema: downstreamMcpConnectorSchema });
  }

  async delete(connectorId: string): Promise<void> {
    await this.inventory.get('downstream_mcp', connectorId);
    return this.transport.request<void>({ method: 'DELETE', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}` });
  }

  async discover(connectorId: string): Promise<z.infer<typeof downstreamMcpConnectorSchema>> {
    await this.requireShared(connectorId);
    return this.transport.request({ method: 'POST', path: `/admin/connectors/mcp/${encodeURIComponent(connectorId)}/discoveries`, outputSchema: downstreamMcpConnectorSchema });
  }
}
