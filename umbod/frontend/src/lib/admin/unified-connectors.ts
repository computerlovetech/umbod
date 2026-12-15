import { resolve } from '$app/paths';
import type { Path, ResolvedPathname } from '$app/types';
import { matchedPathname } from '#lib/workspace/navigation.js';
import { connectorCapabilities } from './connector-capabilities.js';
import { mapConnectorApiItem, type ConnectorListItem } from './connectors.js';
import type { DownstreamMcpConnectorSummary } from './downstream-mcp-connectors.js';
import type { ConnectorInventory, Inventory } from './connector-inventory.js';
import { isOperationalError, SchemaValidationError } from './infrastructure/transport.js';
import type { PortableConnectorSummary } from './portable-connectors/domain/schemas.js';

export type ExistingSetupKind = 'native' | 'mcp';
export type UnifiedConnectorKind = ExistingSetupKind | 'portable';

export const connectorWorkspaceRoutes = {
  native: 'admin/connectors',
  mcp: 'admin/downstream-mcp-connectors',
  portable: 'admin/portable-connectors'
} as const satisfies Readonly<Record<UnifiedConnectorKind, Path>>;

type ConnectorWorkspacePath = (typeof connectorWorkspaceRoutes)[UnifiedConnectorKind];

export function connectorWorkspacePath(url: Pick<URL, 'pathname'>): ConnectorWorkspacePath | undefined {
  const pathname = matchedPathname(url.pathname);
  return Object.values(connectorWorkspaceRoutes).find((path) => `/${path}` === pathname);
}

export function resolveConnectorWorkspaceLocation(path: ConnectorWorkspacePath, url: URL): ResolvedPathname {
  const { search, hash } = url;
  if (search) return resolve(`${path}?${search.slice(1)}${hash}`);
  return resolve(hash ? `${path}#${hash.slice(1)}` : path);
}

export function connectorSetupHref(kind: ExistingSetupKind, capability: string | null): ResolvedPathname {
  const query = new URLSearchParams();
  if (kind === 'native') query.set('setup', 'native');
  if (capability) query.set('capability', capability);
  const path = connectorWorkspaceRoutes[kind];
  return resolve(query.size ? `${path}?${query}` : path);
}

export function connectorWorkspaceHref(row: Pick<UnifiedConnectorRow, 'kind' | 'id'>, requestedCapability: string | null): ResolvedPathname {
  const query = new URLSearchParams({ connector: row.id });
  const capability = connectorCapabilities.find((value) => value === requestedCapability);
  if (capability) query.set('capability', capability);
  return resolve(`${connectorWorkspaceRoutes[row.kind]}?${query}`);
}

type ConnectorRowIdentity = { id: string; name: string; iconDataUrl?: string };

export type PortableConnectorRow = Readonly<ConnectorRowIdentity & {
  kind: 'portable';
  description: string;
  configured: boolean;
}>;

export type UnifiedConnectorRow = Readonly<ConnectorRowIdentity & { kind: ExistingSetupKind; status: string }> | PortableConnectorRow;

export function portableDuplicateReference(row: PortableConnectorRow, inventory: readonly UnifiedConnectorRow[]): string | undefined {
  return inventory.some((other) => other.kind === 'portable' && other.id !== row.id && other.name === row.name)
    ? row.id.slice(-8)
    : undefined;
}

export function portableConfigurationStatus(configured: boolean): string {
  return configured ? 'Configured' : 'Not configured';
}

export type UnifiedConnectorInventory = {
  unifiedRows: readonly UnifiedConnectorRow[];
  unavailableKinds: readonly UnifiedConnectorKind[];
  nativeAvailable: boolean;
};

type InventoryApi = { inventory: Pick<ConnectorInventory, 'list'> };

async function readInventory(api: InventoryApi): Promise<Inventory> {
  try {
    return await api.inventory.list();
  } catch (error) {
    if (!isOperationalError(error) && !(error instanceof SyntaxError) && !(error instanceof SchemaValidationError && error.direction === 'inbound')) throw error;
    const unavailable = { status: 'unavailable' } as const;
    return { native: unavailable, downstream_mcp: unavailable, portable: unavailable };
  }
}

function compareConnectorNames(left: { name: string }, right: { name: string }): number {
  return left.name.localeCompare(right.name);
}

export async function loadUnifiedConnectorInventory(api: InventoryApi): Promise<{
  native: { status: 'available' | 'unavailable'; connectors: ConnectorListItem[] };
  mcp: { connectors: DownstreamMcpConnectorSummary[] };
  inventory: UnifiedConnectorInventory;
}> {
  const { native, downstream_mcp: mcp, portable } = await readInventory(api);
  const unavailableKinds: UnifiedConnectorKind[] = [];
  if (native.status === 'unavailable') unavailableKinds.push('native');
  if (mcp.status === 'unavailable') unavailableKinds.push('mcp');
  if (portable.status === 'unavailable') unavailableKinds.push('portable');
  const nativeConnectors = native.status === 'available' ? native.connectors.map(mapConnectorApiItem) : [];
  const mcpConnectors = mcp.status === 'available' ? mcp.connectors : [];
  const unifiedRows = [
    ...nativeConnectors.filter((connector) => connector.isConfigured).map(nativeRow),
    ...mcpConnectors.map(mcpRow),
    ...(portable.status === 'available' ? portable.connectors.map(portableRow) : [])
  ].sort(compareConnectorNames);
  return {
    native: { status: native.status, connectors: nativeConnectors },
    mcp: { connectors: mcpConnectors },
    inventory: { unifiedRows, unavailableKinds, nativeAvailable: nativeConnectors.some((connector) => !connector.isConfigured) }
  };
}

export function portableRow({ connector_id, name, description, configured }: PortableConnectorSummary): PortableConnectorRow {
  return { kind: 'portable', id: connector_id, name, description, configured };
}

export function isPortableRow(row: UnifiedConnectorRow): row is PortableConnectorRow {
  return row.kind === 'portable';
}

export function nativeRow({ id, name, publicationStatus, iconDataUrl }: ConnectorListItem): UnifiedConnectorRow {
  return { kind: 'native', id, name, status: publicationStatus, iconDataUrl };
}


export function mcpRow(connector: DownstreamMcpConnectorSummary): UnifiedConnectorRow {
  return {
    kind: 'mcp', id: connector.connector_id, name: connector.display_name,
    status: connector.publication_status === 'published' ? 'Published' : 'Unpublished',
    iconDataUrl: connector.icon_url || undefined
  };
}
