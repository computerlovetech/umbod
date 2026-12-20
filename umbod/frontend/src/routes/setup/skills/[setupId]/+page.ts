import type { PageLoad } from './$types';
import { requireAdministration } from '#lib/admin/require-administration.js';

export const load: PageLoad = requireAdministration;
