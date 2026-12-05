import { error } from '@sveltejs/kit';
import { filesystemEnabled } from '#lib/admin/infrastructure/public-configuration.js';
import type { PageLoad } from './$types';

type NamespacesLoadEvent = Pick<Parameters<PageLoad>[0], 'parent'>;

export async function load({ parent }: NamespacesLoadEvent): Promise<void> {
  if (!filesystemEnabled(await parent())) error(404, 'Not Found');
}
