import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
import { isPortableRow, loadUnifiedConnectorInventory } from '#lib/admin/unified-connectors.js';
import { portableRevisionPinSchema, type PortableRevisionPin } from '#lib/admin/portable-connectors/domain/revision.js';
import type { PageLoad } from './$types';

function revisionPin(params: URLSearchParams): PortableRevisionPin | 'invalid' | undefined {
  const keys = ['connector', 'expected_active_revision_id', 'candidate_revision_id', 'review_id'];
  if (params.getAll('connector').length > 1) return 'invalid';
  if (!keys.slice(1).some((key) => params.has(key))) return undefined;
  if (!keys.every((key) => params.getAll(key).length === 1)) return 'invalid';
  const parsed = portableRevisionPinSchema.safeParse(Object.fromEntries(keys.map((key) => [key, params.get(key)])));
  return parsed.success ? parsed.data : 'invalid';
}

export const load: PageLoad = async ({ fetch, url }) => {
  const { inventory } = await loadUnifiedConnectorInventory(adminApi(fetch));
  const connectors = inventory.unifiedRows.filter(isPortableRow);
  const pin = revisionPin(url.searchParams);
  const requestedId = url.searchParams.get('connector');
  const selected = requestedId === null ? connectors[0] : connectors.find((connector) => connector.id === requestedId);
  if (pin === 'invalid' || (pin && !selected)) {
    return { ...inventory, connectors, selected: undefined, invalidReview: true };
  }
  return { ...inventory, connectors, selected, revisionPin: pin, invalidReview: false };
};
