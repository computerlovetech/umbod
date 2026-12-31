import { composePickers, presentations, type PermissionPickers } from '#lib/components/admin/group-permissions/target-pickers.js';
import { error } from '@sveltejs/kit';
import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { LayoutLoadEvent } from './$types';

export async function load({ fetch, parent }: Pick<LayoutLoadEvent, 'fetch' | 'parent'>): Promise<{ permissionPickers: PermissionPickers }> {
  await parent();
  try {
    const catalogue = await adminApi(fetch).permissionTargets.catalogue();
    return { permissionPickers: composePickers(catalogue, presentations) };
  } catch (cause) {
    if (cause instanceof HttpError && (cause.status === 401 || cause.status === 403)) error(cause.status, cause.statusText);
    throw cause;
  }
}
