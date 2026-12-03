import type { LayoutLoad } from './$types';
import { publicConfigurationProvider } from '#lib/admin/infrastructure/public-configuration.js';
import { resolveWorkspaceSession } from '#lib/workspace/session-presentation.js';

export const ssr = false;
export const load = (async () => {
  const { mode } = await publicConfigurationProvider.get();
  return { sessionPresentation: resolveWorkspaceSession(mode), accountIdentity: { kind: 'hidden' as const } };
}) satisfies LayoutLoad;
