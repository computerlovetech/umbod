import { GroupPermissionsRouteState } from '#lib/components/admin/group-permissions/group-permissions-route-state.svelte.js';
import { resolveWorkspaceHref } from '#lib/workspace/navigation.js';
import { error, redirect } from '@sveltejs/kit';
import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { LayoutData } from './$types';
import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';

export async function load({ fetch, parent, url }: {
  fetch: typeof globalThis.fetch;
  parent: () => Promise<Pick<LayoutData, 'permissionPickers'>>;
  url: URL;
}): Promise<{ permissionGroups: CatalogueGroup[] }> {
  const { permissionPickers } = await parent();
  const route = new GroupPermissionsRouteState(() => url, () => permissionPickers);
  const { picker, id, valid } = route.selection;
  if (!valid || !picker) return { permissionGroups: [] };
  if (route.requestedTab !== route.activeTab) redirect(307, resolveWorkspaceHref(picker.href(route.activeTab, id)));
  if ('directory' in picker) return { permissionGroups: [] };
  try {
    const permissionGroups = await adminApi(fetch).groups.list();
    const ids = permissionGroups.map((group) => group.group_id).filter((id) => picker.valid(id));
    if (new Set(ids).size !== ids.length || new Set(permissionGroups.map((group) => group.instance_id)).size !== permissionGroups.length) error(502, 'Ambiguous permission group directory');
    return { permissionGroups };
  } catch (cause) {
    if (cause instanceof HttpError && (cause.status === 401 || cause.status === 403)) error(cause.status, cause.statusText);
    throw cause;
  }
}
