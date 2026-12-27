import { error, redirect } from '@sveltejs/kit';
import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
import { mcpSetupHref, connectorWorkspaceHref, loadUnifiedConnectorInventory } from '#lib/admin/unified-connectors.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch, url }) => {
  if (url.searchParams.has('connector') || url.searchParams.has('setup')) error(404, 'Connector route not found.');
  const { inventory } = await loadUnifiedConnectorInventory(adminApi(fetch));
  const first = inventory.unifiedRows[0];
  const capability = url.searchParams.get('capability');
  redirect(307, first ? connectorWorkspaceHref(first, capability) : mcpSetupHref(url));
};
