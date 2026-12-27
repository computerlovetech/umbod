import { resolve } from '$app/paths';
import type { Path, ResolvedPathname } from '$app/types';
import { matchedPathname } from '#lib/workspace/navigation.js';
import { connectorCapabilities } from './connector-capabilities.js';
import type { DownstreamMcpConnectorSummary } from './downstream-mcp-connectors.js';
import type { ConnectorInventory, Inventory } from './connector-inventory.js';
import { isOperationalError, SchemaValidationError } from './infrastructure/transport.js';
import type { SdkConnectorSummary } from './sdk-connectors/domain/schemas.js';

export type UnifiedConnectorKind = 'mcp' | 'sdk';

export const connectorWorkspaceRoutes = {
  mcp: 'admin/downstream-mcp-connectors',
  sdk: 'admin/sdk-connectors'
} as const satisfies Readonly<Record<UnifiedConnectorKind, Path>>;

type ConnectorWorkspacePath = 'admin/connectors' | (typeof connectorWorkspaceRoutes)[UnifiedConnectorKind];

export function connectorWorkspacePath(url: Pick<URL, 'pathname'>): ConnectorWorkspacePath | undefined {
  const pathname = matchedPathname(url.pathname);
  if (pathname === '/admin/connectors') return 'admin/connectors';
  return Object.values(connectorWorkspaceRoutes).find((path) => `/${path}` === pathname);
}

export function resolveConnectorWorkspaceLocation(path: ConnectorWorkspacePath, url: URL): ResolvedPathname {
  const { search, hash } = url;
  if (search) return resolve(`${path}?${search.slice(1)}${hash}`);
  return resolve(hash ? `${path}#${hash.slice(1)}` : path);
}

export function mcpSetupHref(workspace?: Pick<URL, 'href'>): ResolvedPathname {
  const path = connectorWorkspaceRoutes.mcp;
  if (!workspace) return resolve(path);
  const destination = new URL(workspace.href);
  for (const key of ['connector', 'expected_active_revision_id', 'candidate_revision_id', 'review_id']) {
    destination.searchParams.delete(key);
  }
  return resolveConnectorWorkspaceLocation(path, destination);
}

export function connectorWorkspaceHref(row: Pick<UnifiedConnectorRow, 'kind' | 'id'>, requestedCapability: string | null): ResolvedPathname {
  const query = new URLSearchParams({ connector: row.id });
  const capability = connectorCapabilities.find((value) => value === requestedCapability);
  if (capability) query.set('capability', capability);
  return resolve(`${connectorWorkspaceRoutes[row.kind]}?${query}`);
}

type ConnectorRowIdentity = { id: string; name: string; iconDataUrl?: string };

export type SdkConnectorRow = Readonly<ConnectorRowIdentity & {
  kind: 'sdk';
  description: string;
  configured: boolean;
  ready: boolean;
  status: SdkConnectorSummary['status'];
  availableActions: SdkConnectorSummary['available_actions'];
  installation?: SdkConnectorSummary['installation'];
}>;

export type UnifiedConnectorRow = Readonly<ConnectorRowIdentity & { kind: 'mcp'; status: string }> | SdkConnectorRow;

export function sdkDuplicateReference(row: SdkConnectorRow, inventory: readonly UnifiedConnectorRow[]): string | undefined {
  return inventory.some((other) => other.kind === 'sdk' && other.id !== row.id && other.name === row.name)
    ? row.id.slice(-8)
    : undefined;
}

export function sdkOrigin(installation: SdkConnectorRow['installation']): string {
  if (!installation) return 'Submitted via MCP';
  const { distribution, directory, delivery_generation, delivery_status } = installation;
  const generation = Number.isSafeInteger(delivery_generation) ? ` · Generation ${delivery_generation}` : '';
  const status = { current: 'Current', pending: 'Update pending', failed: 'Delivery failed' };
  return `Installed · ${distribution} / ${directory}${generation} · ${status[delivery_status]}`;
}

export function sdkConfigurationStatus(configured: boolean): string {
  return configured ? 'Configured' : 'Not configured';
}

export type UnifiedConnectorInventory = {
  unifiedRows: readonly UnifiedConnectorRow[];
  unavailableKinds: readonly UnifiedConnectorKind[];
};

type InventoryApi = { inventory: Pick<ConnectorInventory, 'list'> };

async function readInventory(api: InventoryApi): Promise<Inventory> {
  try {
    return await api.inventory.list();
  } catch (error) {
    if (!isOperationalError(error) && !(error instanceof SyntaxError) && !(error instanceof SchemaValidationError && error.direction === 'inbound')) throw error;
    const unavailable = { status: 'unavailable' } as const;
    return { downstream_mcp: unavailable, sdk: unavailable };
  }
}

function compareConnectorNames(left: { name: string }, right: { name: string }): number {
  return left.name.localeCompare(right.name);
}

export async function loadUnifiedConnectorInventory(api: InventoryApi): Promise<{
  mcp: { connectors: DownstreamMcpConnectorSummary[] };
  inventory: UnifiedConnectorInventory;
}> {
  const { downstream_mcp: mcp, sdk } = await readInventory(api);
  const unavailableKinds: UnifiedConnectorKind[] = [];
  if (mcp.status === 'unavailable') unavailableKinds.push('mcp');
  if (sdk.status === 'unavailable') unavailableKinds.push('sdk');
  const mcpConnectors = mcp.status === 'available' ? mcp.connectors : [];
  const unifiedRows = [
    ...mcpConnectors.map(mcpRow),
    ...(sdk.status === 'available' ? sdk.connectors.map(sdkRow) : [])
  ].sort(compareConnectorNames);
  return {
    mcp: { connectors: mcpConnectors },
    inventory: { unifiedRows, unavailableKinds }
  };
}

export function sdkRow(summary: SdkConnectorSummary): SdkConnectorRow {
  const { connector_id, name, description, configured, ready, installation, status, available_actions, icon_data_url } = summary;
  return {
    kind: 'sdk', id: connector_id, name, description, configured, ready, installation,
    status, availableActions: available_actions, iconDataUrl: icon_data_url
  };
}

export function isSdkRow(row: UnifiedConnectorRow): row is SdkConnectorRow {
  return row.kind === 'sdk';
}

export function mcpRow(connector: DownstreamMcpConnectorSummary): UnifiedConnectorRow {
  return {
    kind: 'mcp', id: connector.connector_id, name: connector.display_name,
    status: connector.publication_status === 'published' ? 'Published' : 'Unpublished',
    iconDataUrl: connector.icon_url || undefined
  };
}
