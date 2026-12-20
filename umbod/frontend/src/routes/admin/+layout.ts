import type { LayoutLoad } from './$types';
import { requireAdministration } from '#lib/admin/require-administration.js';

export const load: LayoutLoad = requireAdministration;
