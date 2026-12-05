import type { LayoutLoad } from './$types';
import { publicConfigurationProvider, type PublicConfiguration } from '#lib/admin/infrastructure/public-configuration.js';
import { resolveWorkspaceSession } from '#lib/workspace/session-presentation.js';

export const ssr = false;
export const load = (async () => {
  const { mode, filesystemEnabled } = await publicConfigurationProvider.get();
  const deployment: Pick<PublicConfiguration, 'filesystemEnabled'> = filesystemEnabled === false ? { filesystemEnabled } : {};
  return { sessionPresentation: resolveWorkspaceSession(mode), accountIdentity: { kind: 'hidden' as const }, ...deployment };
}) satisfies LayoutLoad;
