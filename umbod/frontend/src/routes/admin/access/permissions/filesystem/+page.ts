import { redirect } from '@sveltejs/kit';
import { accessPaths } from '#lib/workspace/access-navigation.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ parent, url }) => {
  if (!(await parent()).filesystemEnabled) redirect(307, `${accessPaths.connectors}${url.search}${new URL(url.href).hash}`);
};
