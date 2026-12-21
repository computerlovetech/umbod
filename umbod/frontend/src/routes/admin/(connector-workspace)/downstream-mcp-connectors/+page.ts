import { error } from '@sveltejs/kit';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import { adminApi } from '#lib/admin/infrastructure/admin-api.js';

import { loadCatalogs } from '#lib/admin/capability-views.js';
import { loadUnifiedConnectorInventory } from '#lib/admin/unified-connectors.js';
import { loadSelectedDetail } from '#lib/admin/selected-detail-facade.js';

import type { PageLoad } from './$types';

export const load: PageLoad = async (event) => {
  const admin = adminApi(event.fetch);
  const { mcp, inventory } = await loadUnifiedConnectorInventory(admin);
  const connectors = mcp.connectors;
  const detail = await loadSelectedDetail({
    summaries: connectors,
    requestedId: event.url.searchParams.get('connector'),
    idOf: (connector) => connector.connector_id,
    loadDetail: async (id) => {
      if (connectors.find((item) => item.connector_id === id)?.authorization_mode === 'personal') {
        const overview = await admin.personalServers.get(id).catch((cause: unknown) => {
          if (cause instanceof AuthenticationRequiredError || cause instanceof HttpError && cause.status === 401) error(401, 'Sign in again to continue.');
          if (cause instanceof HttpError && cause.status === 403) error(403, 'Administration access required.');
          throw cause;
        });
        return { selectedDetail: overview.connector, personalOverview: overview };
      }
      const connector = await admin.inventory.get('downstream_mcp', id);
      const catalogs = connector.authorization_mode === 'shared'
        ? await loadCatalogs(admin.capabilities, 'downstream_mcp', id)
        : undefined;
      return { selectedDetail: connector, ...catalogs };
    }
  });
  const selected = 'selectedDetail' in detail ? detail.selectedDetail : undefined;
  return { ...inventory, connectors, selectedConnectorId: detail.selectedId, ...selected, selectedDetailFailed: 'selectedDetailFailed' in detail };
};

