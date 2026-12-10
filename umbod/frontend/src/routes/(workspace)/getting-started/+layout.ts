import { publicConfigurationProvider } from '#lib/admin/infrastructure/public-configuration.js';
import { resolveInstallerBaseUrl } from '#lib/components/getting-started/installation-url.js';
import type { LayoutLoad } from './$types';

export const load: LayoutLoad = async ({ url }) => {
  const configuration = await publicConfigurationProvider.get();
  const mcpEndpoint = new URL(configuration.mcpBaseUrl, url);
  const mcpPath = mcpEndpoint.pathname.replace(/\/+$/, '');
  mcpEndpoint.pathname = mcpPath.endsWith('/mcp') ? mcpPath : `${mcpPath}/mcp`;
  return {
    installerBaseUrl: resolveInstallerBaseUrl(configuration.apiBaseUrl, url),
    mcpEndpointUrl: mcpEndpoint.href
  };
};
