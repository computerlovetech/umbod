import { error } from '@sveltejs/kit';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ parent }) => {
  if (!(await parent()).filesystemEnabled) error(404, 'Not Found');
};
