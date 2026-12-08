import { resolve } from '$app/paths';
import type { Path, ResolvedPathname } from '$app/types';
import { matchedPathname } from '#lib/workspace/navigation.js';
import { connectorCapabilities } from './connector-capabilities.js';
import { mapConnectorApiItem, type ConnectorListItem } from './connectors.js';
import type { DownstreamMcpConnectorSummary } from './downstream-mcp-connectors.js';
import type { AdminApi } from './infrastructure/admin-api.js';
import { isOperationalError, SchemaValidationError } from './infrastructure/transport.js';
import { loadOpenApiConnectorList } from './openapi-connectors-api.js';
import type { OpenApiConnectorListItem, OpenApiConnectorListPageData } from './openapi-connectors.js';
import type { PortableConnectorSummary } from './portable-connectors/domain/schemas.js';
import type { PortableConnectors } from './portable-connectors/port.js';

export type ExistingSetupKind = 'native' | 'openapi' | 'mcp';
export type UnifiedConnectorKind = ExistingSetupKind | 'portable';

export const connectorWorkspaceRoutes = {
  native: 'admin/connectors',
  openapi: 'admin/openapi-connectors',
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

type InventoryApi = {
  connectors: { connectors: Pick<AdminApi['connectors']['connectors'], 'list'> };
  openApiConnectors: { connectors: Pick<AdminApi['openApiConnectors']['connectors'], 'list'> };
  downstreamMcpConnectors: Pick<AdminApi['downstreamMcpConnectors'], 'list'>;
  portableConnectors: Pick<PortableConnectors, 'list'>;
};

type ConnectorInventory<Item> =
  | { status: 'available'; connectors: Item[] }
  | { status: 'failed'; connectors: [] };

function isInventoryResponseFailure(error: unknown): boolean {
  return isOperationalError(error) || error instanceof SyntaxError || (error instanceof SchemaValidationError && error.direction === 'inbound');
}

async function readOpenApiInventory(api: InventoryApi['openApiConnectors']): Promise<OpenApiConnectorListPageData> {
  try {
    return await loadOpenApiConnectorList(api);
  } catch (error) {
    if (!isInventoryResponseFailure(error)) throw error;
    return { status: 'failed', connectors: [] };
  }
}

async function readInventory<Item>(load: () => Promise<Item[]>): Promise<ConnectorInventory<Item>> {
  try {
    return { status: 'available', connectors: await load() };
  } catch (error) {
    if (!isInventoryResponseFailure(error)) throw error;
    return { status: 'failed', connectors: [] };
  }
}

function compareConnectorNames(left: { name: string }, right: { name: string }): number {
  return left.name.localeCompare(right.name);
}

export async function loadUnifiedConnectorInventory(api: InventoryApi): Promise<{
  native: ConnectorInventory<ConnectorListItem>;
  openapi: OpenApiConnectorListPageData;
  mcp: ConnectorInventory<DownstreamMcpConnectorSummary>;
  inventory: UnifiedConnectorInventory;
}> {
  const [native, openapi, mcp, portable] = await Promise.all([
    readInventory(async () => (await api.connectors.connectors.list()).connectors.map(mapConnectorApiItem)),
    readOpenApiInventory(api.openApiConnectors),
    readInventory(async () => (await api.downstreamMcpConnectors.list()).connectors),
    readInventory(async () => (await api.portableConnectors.list()).connectors)
  ]);
  const unavailableKinds: UnifiedConnectorKind[] = [];
  if (native.status === 'failed') unavailableKinds.push('native');
  if (openapi.status === 'failed') unavailableKinds.push('openapi');
  if (mcp.status === 'failed') unavailableKinds.push('mcp');
  if (portable.status === 'failed') unavailableKinds.push('portable');
  const unifiedRows = [
    ...native.connectors.filter((connector) => connector.isConfigured).map(nativeRow),
    ...(openapi.status === 'ready' ? openapi.connectors.map(openApiRow) : []),
    ...mcp.connectors.map(mcpRow),
    ...portable.connectors.map(portableRow)
  ].sort(compareConnectorNames);
  return { native, openapi, mcp, inventory: { unifiedRows, unavailableKinds, nativeAvailable: native.connectors.some((connector) => !connector.isConfigured) } };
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

export function openApiRow({ id, name, publicationStatus }: OpenApiConnectorListItem): UnifiedConnectorRow {
  return { kind: 'openapi', id, name, status: publicationStatus };
}

export function mcpRow(connector: DownstreamMcpConnectorSummary): UnifiedConnectorRow {
  return {
    kind: 'mcp', id: connector.connector_id, name: connector.display_name,
    status: connector.publication_status === 'published' ? 'Published' : 'Unpublished',
    iconDataUrl: connector.icon_url || undefined
  };
}
