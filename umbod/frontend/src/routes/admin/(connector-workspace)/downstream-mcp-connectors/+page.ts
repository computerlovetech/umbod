import { adminApi } from '#lib/admin/infrastructure/admin-api.js';

import { loadCatalogs } from '#lib/admin/capability-views.js';
import { loadUnifiedConnectorInventory } from '#lib/admin/unified-connectors.js';
import { loadSelectedDetail } from '#lib/admin/selected-detail-facade.js';

import type { PageLoad } from './$types';

export const load: PageLoad = async (event) => {
  const admin = adminApi(event.fetch);
  const { mcp, inventory } = await loadUnifiedConnectorInventory(admin);
  const api = admin.downstreamMcpConnectors;
  const connectors = mcp.connectors;
  const detail = await loadSelectedDetail({
    summaries: connectors,
    requestedId: event.url.searchParams.get('connector'),
    idOf: (connector) => connector.connector_id,
    loadDetail: async (id) => {
      const connector = await api.get(id);
      const catalogs = connector.authorization_mode === 'shared'
        ? await loadCatalogs(admin.capabilities, 'downstream_mcp', id)
        : undefined;
      return { selectedDetail: connector, ...catalogs };
    }
  });
  const selected = 'selectedDetail' in detail ? detail.selectedDetail : undefined;
  return { ...inventory, connectors, selectedConnectorId: detail.selectedId, selectedDetail: selected?.selectedDetail, catalog: selected?.catalog, promptCatalog: selected?.promptCatalog, resourceCatalog: selected?.resourceCatalog, invocationPolicies: selected?.invocationPolicies, selectedDetailFailed: 'selectedDetailFailed' in detail };
};

