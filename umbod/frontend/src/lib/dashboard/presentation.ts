import type { CatalogueConnector } from './domain/schemas';

export function catalogueConnectorId(connector: CatalogueConnector): string {
  return `${connector.kind}:${connector.connector_id}`;
}
