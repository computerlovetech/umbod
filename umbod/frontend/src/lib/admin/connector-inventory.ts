import { z } from 'zod';
import type { ConnectorKind } from './capability-descriptions';
import { connectorApiItemSchema } from './connectors';
import { downstreamMcpConnectorSchema, downstreamMcpConnectorSummarySchema, type DownstreamMcpConnectorSummary } from './downstream-mcp-connectors';
import { portableConnectorSummarySchema } from './portable-connectors/domain/schemas';

const actions = connectorApiItemSchema.shape.available_actions;
const nativeSummary = connectorApiItemSchema.strip().extend({
  extension: connectorApiItemSchema.shape.extension.strip(),
  available_actions: z.array(z.string()).transform((values) =>
    values.filter((value): value is z.infer<typeof actions.element> => actions.element.safeParse(value).success)
  )
});

const downstreamSummary = downstreamMcpConnectorSummarySchema.strip().omit({ connector_id: true }).extend({
  id: downstreamMcpConnectorSummarySchema.shape.connector_id,
  health: downstreamMcpConnectorSummarySchema.shape.health.strip(),
  endpoint_url: z.never().optional()
}).transform(({ id, ...summary }): DownstreamMcpConnectorSummary => ({ ...summary, connector_id: id }));

const portableSummary = portableConnectorSummarySchema.omit({ connector_id: true, name: true }).extend({
  id: portableConnectorSummarySchema.shape.connector_id,
  display_name: portableConnectorSummarySchema.shape.name
}).transform(({ id, display_name, ...summary }) => ({ ...summary, connector_id: id, name: display_name }));

function filtered<T extends z.ZodType>(kind: ConnectorKind, summary: T): z.ZodType<{
  status: 'available';
  connectors: z.output<T>[];
}> {
  const group = z.object({ kind: z.literal(kind), status: z.literal('available'), connectors: z.array(summary) });
  return z.object({ items: z.tuple([group]) }).transform(({ items: [{ status, connectors }] }) => ({ status, connectors }));
}

export const filteredSchemas = {
  native: filtered('native', nativeSummary),
  downstream_mcp: filtered('downstream_mcp', downstreamSummary),
  portable: filtered('portable', portableSummary)
};

function section<T>(items: unknown[], kind: ConnectorKind, schema: z.ZodType<T>): T | { status: 'unavailable' } {
  const matches = items.filter((item) => typeof item === 'object' && item !== null && 'kind' in item && item.kind === kind);
  const result = schema.safeParse({ items: matches });
  return result.success ? result.data : { status: 'unavailable' };
}

export const inventorySchema = z.object({ items: z.array(z.unknown()) }).transform(({ items }) => ({
  native: section(items, 'native', filteredSchemas.native),
  downstream_mcp: section(items, 'downstream_mcp', filteredSchemas.downstream_mcp),
  portable: section(items, 'portable', filteredSchemas.portable)
}));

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
