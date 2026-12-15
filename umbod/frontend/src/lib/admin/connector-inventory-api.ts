import type { z } from 'zod';
import { connectorKindSchema, type ConnectorKind } from './capability-descriptions';
import {
  detailSchemas, filteredSchemas, inventorySchema,
  type AvailableInventory, type ConnectorInventory, type Inventory, type InventoryDetail
} from './connector-inventory';
import { connectorTargetSchema } from './connector-target';
import { SchemaValidationError, type Transport } from './infrastructure/transport';

const path = '/admin/connectors/inventory';

export class ConnectorInventoryRoute implements ConnectorInventory {
  constructor(private readonly transport: Transport) {}

  list(signal?: AbortSignal): Promise<Inventory> {
    return this.transport.request({ method: 'GET', path, signal, outputSchema: inventorySchema });
  }

  listKind<K extends ConnectorKind>(kind: K, signal?: AbortSignal): Promise<AvailableInventory<K>>;
  async listKind(kind: ConnectorKind, signal?: AbortSignal): Promise<AvailableInventory<ConnectorKind>> {
    const query = connectorKindSchema.safeParse(kind);
    if (!query.success) throw new SchemaValidationError('outbound', query.error.issues);
    return this.transport.request<AvailableInventory<ConnectorKind>>({
      method: 'GET', path: `${path}?kind=${kind}`, signal, outputSchema: filteredSchemas[kind]
    });
  }

  get<K extends ConnectorKind>(kind: K, id: string, signal?: AbortSignal): Promise<InventoryDetail<K>>;
  async get(kind: ConnectorKind, id: string, signal?: AbortSignal): Promise<InventoryDetail<ConnectorKind>> {
    const request = connectorTargetSchema.safeParse({ kind, id });
    if (!request.success) throw new SchemaValidationError('outbound', request.error.issues);
    const schema: z.ZodType<InventoryDetail<ConnectorKind>> = detailSchemas[kind];
    return this.transport.request({
      method: 'GET', path: `${path}/${kind}/${encodeURIComponent(id)}`, signal,
      outputSchema: schema.refine((item) => ('id' in item ? item.id : item.connector_id) === id)
    });
  }
}
