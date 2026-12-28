import type { CatalogueConnector } from '#lib/dashboard/domain/schemas.js';
import { catalogueConnectorId } from '#lib/dashboard/presentation.js';
import type { DashboardController } from '#lib/dashboard/state/port.js';
import { tick } from 'svelte';

export class TechnicalDetails {
  expanded = $state(false);
  setExpanded = (expanded: boolean): void => { this.expanded = expanded; };
}

export class ConnectorView {
  query = $state('');
  filter = $state('all');
  tab = $state('Overview');

  constructor(private readonly controller: () => DashboardController) {}

  get matches(): CatalogueConnector[] {
    const query = this.query.trim().toLowerCase();
    return this.controller().connectors.filter((item) =>
      (this.filter === 'all' || this.filter === item.ownership) && item.display_name.toLowerCase().includes(query)
    );
  }

  displayName(item: CatalogueConnector): string {
    const matches = this.controller().connectors.filter((other) =>
      other.display_name === item.display_name && other.ownership === item.ownership
    );
    if (matches.length < 2) return item.display_name;
    const kind = item.kind === 'sdk' ? 'SDK' : 'MCP';
    const duplicate = matches.some((other) => other.kind === item.kind && other.connector_id !== item.connector_id);
    return item.display_name + ' · ' + kind + (duplicate ? ' · ' + item.connector_id : '');
  }

  search = (value: string): void => { this.query = value; };
  setFilter = (value: string): void => { this.filter = value; };
  selectTab = (tab: string): void => { this.tab = tab; };

  open = async (item: CatalogueConnector): Promise<void> => {
    this.tab = 'Overview';
    this.controller().selectConnector(catalogueConnectorId(item));
    await tick();
    document.getElementById('connector-name')?.focus();
  };

  back = async (): Promise<void> => {
    const id = this.controller().selectedId;
    this.controller().selectConnector('');
    await tick();
    document.getElementById('connector-' + id)?.focus();
  };
}
