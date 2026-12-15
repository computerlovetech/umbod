import { z } from 'zod';
import type { ConnectorKind } from './capability-descriptions';
import { connectorApiItemSchema } from './connectors';
import { downstreamMcpConnectorSchema, downstreamMcpConnectorSummarySchema } from './downstream-mcp-connectors';
import { portableConnectorSummarySchema } from './portable-connectors/domain/schemas';

const available = <T extends z.ZodType>(item: T): z.ZodObject<{
  status: z.ZodLiteral<'available'>;
  connectors: z.ZodArray<T>;
}, z.core.$strict> => z.strictObject({ status: z.literal('available'), connectors: z.array(item) });

const native = available(connectorApiItemSchema);
const downstream = available(downstreamMcpConnectorSummarySchema);
const portable = available(portableConnectorSummarySchema);
const unavailable = z.strictObject({ status: z.literal('unavailable') });

export const inventorySchema = z.strictObject({
  native: z.union([native, unavailable]).catch({ status: 'unavailable' }),
  downstream_mcp: z.union([downstream, unavailable]).catch({ status: 'unavailable' }),
  portable: z.union([portable, unavailable]).catch({ status: 'unavailable' })
});

export const filteredSchemas = {
  native: z.strictObject({ native }).transform((response) => response.native),
  downstream_mcp: z.strictObject({ downstream_mcp: downstream }).transform((response) => response.downstream_mcp),
  portable: z.strictObject({ portable }).transform((response) => response.portable)
};

export const detailSchemas = {
  native: connectorApiItemSchema,
  downstream_mcp: downstreamMcpConnectorSchema,
  portable: portableConnectorSummarySchema.strict()
};

export type Inventory = z.infer<typeof inventorySchema>;
export type AvailableInventory<K extends ConnectorKind> = z.infer<(typeof filteredSchemas)[K]>;
export type InventoryDetail<K extends ConnectorKind> = z.infer<(typeof detailSchemas)[K]>;

export interface ConnectorInventory {
  list(signal?: AbortSignal): Promise<Inventory>;
  listKind<K extends ConnectorKind>(kind: K, signal?: AbortSignal): Promise<AvailableInventory<K>>;
  get<K extends ConnectorKind>(kind: K, id: string, signal?: AbortSignal): Promise<InventoryDetail<K>>;
}
