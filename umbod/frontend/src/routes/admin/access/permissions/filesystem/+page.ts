import { redirect } from '@sveltejs/kit';
import { filesystemEnabled } from '#lib/admin/infrastructure/public-configuration.js';
import { accessPaths } from '#lib/workspace/access-navigation.js';
import type { PageLoad } from './$types';

type FilesystemPermissionsLoadEvent = Pick<Parameters<PageLoad>[0], 'parent' | 'url'>;

export async function load({ parent, url }: FilesystemPermissionsLoadEvent): Promise<void> {
  if (!filesystemEnabled(await parent())) redirect(307, `${accessPaths.connectors}${url.search}`);
}
